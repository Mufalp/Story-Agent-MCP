"""Offline backend benchmarks on disposable copies of synthetic stories."""

import argparse
import json
import math
import os
import platform
import sqlite3
import statistics
import subprocess
import tempfile
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from time import perf_counter_ns

from database import CURRENT_SCHEMA_VERSION, Database
from mcp_server import get_character_result, get_scene_context_result
from services import (
    FastEmbedder, ProjectRegistry, RetrievalService, StoryService,
    StoryWorkspaceService,
)
from services.workflow_service import (
    PendingCharacterFact, PendingEvent, PendingLore, PendingRelationship,
)
from tools.generate_test_story import GeneratorConfig, generate_story


PRESETS = {
    "small": dict(chapters=5, characters=5, relationships=5, lore=8, words_per_chapter=90),
    "medium": dict(chapters=50, characters=12, relationships=20, lore=20, words_per_chapter=90),
    "large": dict(chapters=120, characters=20, relationships=40, lore=35, words_per_chapter=90),
}
DEFAULT_PROJECTS_DIR = Path(__file__).resolve().parents[1] / "data" / "projects"


@dataclass(frozen=True)
class BenchmarkConfig:
    iterations: int = 7
    warmup: int = 2
    rebuild_iterations: int = 1

    def __post_init__(self):
        for name, minimum, maximum in (
            ("iterations", 1, 100), ("warmup", 0, 20),
            ("rebuild_iterations", 0, 5),
        ):
            value = getattr(self, name)
            if not isinstance(value, int) or isinstance(value, bool) or not minimum <= value <= maximum:
                raise ValueError(f"{name} must be between {minimum} and {maximum}")


def _elapsed_ms(fn):
    start = perf_counter_ns()
    result = fn()
    return (perf_counter_ns() - start) / 1_000_000, result


def _stats(samples):
    if not samples or any(not math.isfinite(value) or value < 0 for value in samples):
        raise ValueError("benchmark samples must be finite and non-negative")
    ordered = sorted(samples)
    return {
        "samples_ms": [round(value, 6) for value in samples],
        "median_ms": round(statistics.median(samples), 6),
        "mean_ms": round(statistics.mean(samples), 6),
        "min_ms": round(ordered[0], 6),
        "max_ms": round(ordered[-1], 6),
        "p95_ms": round(ordered[math.ceil(0.95 * len(ordered)) - 1], 6),
    }


def _measure(fn, config):
    for _ in range(config.warmup):
        fn()
    return _stats([_elapsed_ms(fn)[0] for _ in range(config.iterations)])


def _backup(source: Path, destination: Path):
    """SQLite's backup API copies WAL-aware state into a disposable database."""
    source_uri = f"{source.resolve().as_uri()}?mode=ro"
    with sqlite3.connect(source_uri, uri=True) as source_db, sqlite3.connect(destination) as target_db:
        source_db.backup(target_db)


def _git_revision():
    try:
        result = subprocess.run(
            ["git", "rev-parse", "--short", "HEAD"],
            cwd=Path(__file__).resolve().parents[1], capture_output=True,
            text=True, timeout=2, check=True,
        )
        return result.stdout.strip() or None
    except (OSError, subprocess.SubprocessError):
        return None


def _commit_pair(path: Path, chapter_number: int):
    """Prepare a nontrivial chapter outside timings, then time commit and undo."""
    story = StoryService(Database(path))
    workspace = StoryWorkspaceService(story)
    active = workspace.get_current_draft()
    if active is not None:
        workspace.discard_current_draft()
    with story.database.connect() as connection:
        last_draft = connection.execute(
            "SELECT COALESCE(MAX(chapter_number), 0) FROM draft_chapters"
        ).fetchone()[0]
    chapter_number = max(chapter_number, int(last_draft) + 1)
    characters = story.list_characters()
    content = (
        f"{characters[0].name} refused the commander's order at Location_001. "
        f"{characters[0].name} found evidence about Artifact_001 and told the council. "
        "The rival faction questioned their loyalty. " * 15
    )
    workspace.append_to_draft(chapter_number, "Benchmark commit chapter", content,
                              "A council dispute reveals an artifact clue.")
    proposals = [
        PendingEvent(type="event", description=f"Benchmark discovery {chapter_number}-1",
                     event_at=datetime(2050, 1, 1, tzinfo=timezone.utc),
                     character_name=characters[0].name, evidence="found evidence"),
        PendingEvent(type="event", description=f"Benchmark council dispute {chapter_number}-2",
                     event_at=datetime(2050, 1, 2, tzinfo=timezone.utc),
                     character_name=characters[0].name, evidence="council"),
        PendingCharacterFact(type="character_fact", character=characters[0].name,
                             fact=f"Knows a benchmark clue in chapter {chapter_number}.",
                             evidence="found evidence"),
        PendingCharacterFact(type="character_fact", character=characters[0].name,
                             fact=f"Defied a benchmark commander in chapter {chapter_number}.",
                             evidence="refused"),
        PendingLore(type="lore", topic=f"Benchmark Lore {chapter_number}",
                    content="Artifact_001 is linked to the council dispute.",
                    evidence="Artifact_001"),
    ]
    if len(characters) >= 2:
        proposals.append(PendingRelationship(
            type="relationship", character_a=characters[0].name,
            character_b=characters[1].name, relationship_type="benchmark allies",
            description="They agree to investigate the council.", evidence="council",
        ))
    saved = workspace.save_pending_changes(proposals)
    ids = [item["id"] for item in saved["changes"]]
    workspace.mark_draft_ready()
    commit_ms, receipt = _elapsed_ms(lambda: workspace.commit_current_draft(
        ids, [], continuity_reviewed=True,
    ))
    assert receipt["applied_change_counts"]["event"] == 2
    assert story.get_chapter_by_number(chapter_number) is not None
    undo_ms, _ = _elapsed_ms(lambda: workspace.undo_last_commit(receipt["canonical_version_id"]))
    assert story.get_chapter_by_number(chapter_number) is None
    return commit_ms, undo_ms


def _benchmark_on_temp_project(registry, primary_id, label, config, embedder):
    path = registry.registered_database_path(primary_id)
    operations = {}
    cold_ms, story = _elapsed_ms(lambda: StoryService(Database(path)))
    operations["service_open_first"] = _stats([cold_ms])
    operations["service_reopen_warm"] = _measure(lambda: StoryService(Database(path)), config)
    workspace = StoryWorkspaceService(story)
    chapters = story.list_chapters()
    characters = story.list_characters()
    if not chapters or not characters:
        raise ValueError("benchmark requires a synthetic project with chapters and characters")
    last = chapters[-1].number
    names = [character.name for character in characters[:3]]
    first = characters[0]
    relation = None
    for left in characters:
        for right in characters:
            if left.id < right.id:
                relation = story.get_relationship(left.id, right.id)
                if relation:
                    break
        if relation:
            break
    if relation is None:
        raise ValueError("benchmark requires at least one relationship")

    reads = {
        "get_character": lambda: story.get_character(first.id),
        "get_relationship": lambda: story.get_relationship(relation.source_character_id, relation.target_character_id),
        "get_chapter": lambda: story.get_chapter_by_number(last),
        "get_recent_chapters": lambda: story.get_recent_chapters(3),
        "get_timeline": lambda: story.get_timeline_events(max(1, last - 2), last),
        "list_story_projects": registry.list_projects,
        "get_current_story_project": registry.current_project,
        "scene_context_one": lambda: get_scene_context_result(story, names[:1], last, 2, []),
        "scene_context_multi_lore": lambda: get_scene_context_result(story, names, last, 3, ["Artifact"]),
        "exact_lore_search": lambda: story.search_lore("Artifact"),
        "adapter_get_character": lambda: get_character_result(story, first.name),
        "index_status": lambda: RetrievalService(story, embedder).status(),
    }
    for name, call in reads.items():
        operations[name] = _measure(call, config)

    retrieval = RetrievalService(story, embedder)
    cold_rebuild_ms, rebuilt = _elapsed_ms(retrieval.rebuild)
    operations["index_rebuild_cold"] = _stats([cold_rebuild_ms])
    if config.rebuild_iterations:
        operations["index_rebuild_warm"] = _stats([
            _elapsed_ms(retrieval.rebuild)[0] for _ in range(config.rebuild_iterations)
        ])
    query = "distrust of authority"
    search_result = retrieval.search(query, limit=5)
    if not search_result["results"]:
        raise RuntimeError("synthetic semantic query returned no results")
    operations["query_embedding"] = _measure(lambda: embedder.embed_query(query), config)
    vector = embedder.embed_query(query)

    def scan():
        best = 0.0
        for row in retrieval._candidate_rows(["chapter", "lore", "event", "character_fact"]):
            score = retrieval._cosine_similarity(vector, retrieval._unpack_vector(row["embedding"], row["dimension"]))
            best = max(best, score)
        return best

    operations["semantic_local_scan"] = _measure(scan, config)
    for limit in (3, 5, 10):
        operations[f"semantic_search_top{limit}"] = _measure(
            lambda limit=limit: retrieval.search(query, limit=limit), config,
        )

    # Mutation measurements use independent copies; the measured project is
    # untouched by draft and canonical-write benchmarks.
    with tempfile.TemporaryDirectory(prefix="story-agent-bench-writes-") as temporary:
        draft_path = Path(temporary) / "draft.db"
        _backup(path, draft_path)
        draft_story = StoryService(Database(draft_path))
        draft_workspace = StoryWorkspaceService(draft_story)
        active = draft_workspace.get_current_draft()
        if active:
            draft_workspace.discard_current_draft()
        with draft_story.database.connect() as connection:
            last_draft = connection.execute("SELECT COALESCE(MAX(chapter_number), 0) FROM draft_chapters").fetchone()[0]
        draft_number = max(last + 1, int(last_draft) + 1)
        draft_workspace.append_to_draft(draft_number, "Benchmark draft", "Opening benchmark scene.")
        operations["load_current_draft"] = _measure(draft_workspace.get_current_draft, config)
        operations["draft_status"] = _measure(draft_workspace.status, config)

        def replace_with(content):
            revision = draft_workspace.get_current_draft().revision
            return draft_workspace.replace_current_draft(content, revision)

        def mutable(name, prepare, call):
            samples = []
            for _ in range(config.warmup + config.iterations):
                prepare()
                elapsed, _ = _elapsed_ms(call)
                samples.append(elapsed)
            operations[name] = _stats(samples[config.warmup:])

        base = "Opening benchmark scene."
        mutable("draft_append", lambda: replace_with(base),
                lambda: draft_workspace.append_to_draft(draft_number, "Benchmark draft", "More scene text."))
        mutable("draft_replace", lambda: replace_with(base),
                lambda: replace_with("Revised benchmark scene."))
        mutable("draft_autosave", lambda: replace_with(base),
                lambda: draft_workspace.save_draft(draft_number, "Benchmark draft", base + " Saved addition."))

        commit_samples = []
        undo_samples = []
        for iteration in range(config.warmup + config.iterations):
            commit_path = Path(temporary) / f"commit-{iteration}.db"
            _backup(path, commit_path)
            committed_ms, undone_ms = _commit_pair(commit_path, last + 1)
            if iteration >= config.warmup:
                commit_samples.append(committed_ms)
                undo_samples.append(undone_ms)
        operations["commit_chapter"] = _stats(commit_samples)
        operations["undo_last_commit"] = _stats(undo_samples)

    secondary = generate_story(GeneratorConfig(
        chapters=1, characters=2, relationships=1, lore=1,
        words_per_chapter=40, project_name=f"benchmark-switch-{primary_id[-8:]}",
    ), registry)
    ids = (primary_id, secondary["project_id"])
    def switch_pair():
        registry.select_project(ids[0])
        registry.select_project(ids[1])
    operations["project_switch_pair"] = _measure(switch_pair, config)
    registry.select_project(primary_id)

    with story.database.connect() as connection:
        facts = connection.execute("SELECT COUNT(*) FROM character_facts").fetchone()[0]
        events = connection.execute("SELECT COUNT(*) FROM story_events").fetchone()[0]
        lore = connection.execute("SELECT COUNT(*) FROM lore_entries").fetchone()[0]
        relationships = connection.execute("SELECT COUNT(*) FROM relationships").fetchone()[0]
    return {
        "project": label,
        "project_id": primary_id,
        "scale": {
            "chapters": len(chapters), "characters": len(characters),
            "facts": facts, "relationships": relationships, "events": events,
            "lore_entries": lore, "indexed_chunks": rebuilt["chunk_count"],
        },
        "metadata": {
            "python": platform.python_version(), "platform": platform.system(),
            "architecture": platform.machine(), "logical_cpus": os.cpu_count(),
            "git_revision": _git_revision(), "schema_version": CURRENT_SCHEMA_VERSION,
            "embedding_model": embedder.model_name,
            "adapter_note": "adapter_get_character and scene_context call Python MCP adapter helpers, not stdio transport",
            "cold_note": "service_open_first and index_rebuild_cold are first calls in this process, not flushed OS disk cache",
        },
        "configuration": {
            "iterations": config.iterations, "warmup": config.warmup,
            "rebuild_iterations": config.rebuild_iterations,
            "semantic_query": query, "source_copied": True,
        },
        "semantic_match": {
            "source_type": search_result["results"][0]["source_type"],
            "chapter_number": search_result["results"][0]["chapter_number"],
        },
        "operations": operations,
    }


def benchmark_preset(preset: str, config: BenchmarkConfig, *, embedder=None):
    if preset not in PRESETS:
        raise ValueError(f"unknown preset: {preset}")
    with tempfile.TemporaryDirectory(prefix=f"story-agent-bench-{preset}-") as temporary:
        registry = ProjectRegistry(Path(temporary) / "projects")
        report = generate_story(GeneratorConfig(**PRESETS[preset],
                                                project_name=f"benchmark-{preset}"), registry)
        return _benchmark_on_temp_project(registry, report["project_id"],
                                          report["project"], config,
                                          embedder or FastEmbedder())


def benchmark_project(project_id: str, config: BenchmarkConfig, *, registry=None, embedder=None):
    registry = registry or ProjectRegistry(os.environ.get("STORY_AGENT_PROJECTS_DIR", DEFAULT_PROJECTS_DIR))
    project = registry.get_project(project_id)
    if not project.display_name.startswith("[SYNTHETIC TEST] "):
        raise ValueError("only marked synthetic test projects may be benchmarked")
    source = registry.registered_database_path(project_id)
    with tempfile.TemporaryDirectory(prefix="story-agent-bench-copy-") as temporary:
        disposable = ProjectRegistry(Path(temporary) / "projects")
        copy = disposable.create_project(f"benchmark-copy-{project_id[-8:]}")
        _backup(source, disposable.registered_database_path(copy["project_id"]))
        result = _benchmark_on_temp_project(disposable, copy["project_id"],
                                            project.display_name, config,
                                            embedder or FastEmbedder())
        result["project_id"] = project_id
        return result


def compare_reports(current, baseline):
    comparisons = {}
    for name, timing in current["operations"].items():
        previous = baseline.get("operations", {}).get(name)
        if previous and previous["median_ms"] > 0:
            comparisons[name] = round(
                100 * (timing["median_ms"] - previous["median_ms"]) / previous["median_ms"], 2
            )
    return comparisons


def format_report(report, *, comparisons=None, warn_ms=None, warn_pct=None):
    scale = report["scale"]
    lines = [
        f"Story-Agent Benchmark — {report['project']}",
        f"Chapters {scale['chapters']} | Characters {scale['characters']} | "
        f"Events {scale['events']} | Indexed chunks {scale['indexed_chunks']}",
        f"Embedding: {report['metadata']['embedding_model']} | "
        f"Schema: {report['metadata']['schema_version']}",
        "Operation                         median ms    mean ms     p95 ms",
    ]
    for name, timing in report["operations"].items():
        marker = ""
        if warn_ms and name in warn_ms and timing["median_ms"] > warn_ms[name]:
            marker = "  ! above warning threshold"
        if comparisons and name in comparisons:
            marker += f"  ({comparisons[name]:+.1f}% vs baseline)"
            if warn_pct is not None and comparisons[name] > warn_pct:
                marker += " ! regression warning"
        lines.append(f"{name:32} {timing['median_ms']:9.2f} {timing['mean_ms']:10.2f} {timing['p95_ms']:10.2f}{marker}")
    lines.append("Cold means first call in this process; OS cache was not flushed. No LLM time included.")
    return "\n".join(lines)


def main(argv=None):
    parser = argparse.ArgumentParser(description="Benchmark disposable synthetic story-agent backends")
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--preset", choices=[*PRESETS, "all"])
    source.add_argument("--project-id", help="registered synthetic project ID; benchmark a temporary copy")
    parser.add_argument("--iterations", type=int, default=7)
    parser.add_argument("--warmup", type=int, default=2)
    parser.add_argument("--rebuild-iterations", type=int, default=1)
    parser.add_argument("--json", type=Path, help="write results as a new JSON file (never overwrite)")
    parser.add_argument("--compare", type=Path, help="compare median times with a prior JSON report")
    parser.add_argument("--warn-ms", action="append", default=[], metavar="OPERATION=MS")
    parser.add_argument("--warn-percent", type=float, default=None)
    args = parser.parse_args(argv)
    try:
        config = BenchmarkConfig(args.iterations, args.warmup, args.rebuild_iterations)
    except ValueError as exc:
        parser.error(str(exc))
    warnings = {}
    for item in args.warn_ms:
        try:
            name, value = item.split("=", 1)
            warnings[name] = float(value)
            if not name or not math.isfinite(warnings[name]) or warnings[name] < 0:
                raise ValueError
        except ValueError:
            parser.error("--warn-ms expects OPERATION=non-negative-milliseconds")
    if args.warn_percent is not None and (not math.isfinite(args.warn_percent) or args.warn_percent < 0):
        parser.error("--warn-percent must be non-negative")
    if args.json is not None and args.json.exists():
        parser.error("--json output already exists; choose a new filename")
    previous = json.loads(args.compare.read_text()) if args.compare else None
    if args.preset == "all":
        reports = [benchmark_preset(name, config) for name in PRESETS]
    elif args.preset:
        reports = [benchmark_preset(args.preset, config)]
    else:
        reports = [benchmark_project(args.project_id, config)]
    prior_reports = previous.get("reports", []) if previous else []
    for report in reports:
        baseline = next((
            item for item in prior_reports
            if item.get("scale") == report["scale"]
            and item.get("metadata", {}).get("embedding_model") == report["metadata"]["embedding_model"]
        ), None)
        comparison = compare_reports(report, baseline) if baseline else None
        print(format_report(report, comparisons=comparison, warn_ms=warnings,
                            warn_pct=args.warn_percent))
        print()
    if args.json:
        document = {"format_version": 1, "reports": reports}
        with args.json.open("x", encoding="utf-8") as destination:
            json.dump(document, destination, indent=2)
            destination.write("\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
