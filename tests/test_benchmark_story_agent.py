import hashlib
import json
import math
import re

import pytest

from services import ProjectRegistry
from tools.benchmark_story_agent import (
    BenchmarkConfig, PRESETS, benchmark_preset, benchmark_project,
    compare_reports, main,
)
from tools.generate_test_story import GeneratorConfig, generate_story


class ThemeEmbedder:
    model_name = "benchmark-test-themes-v1"

    def _vector(self, text):
        words = set(re.findall(r"[a-z]+", text.casefold()))
        return [
            float(len(words & {"authority", "commander", "military", "order", "refused"})),
            float(len(words & {"artifact", "stone", "relic"})),
            float(len(words & {"water", "flooded", "deep"})),
        ]

    def embed_documents(self, texts):
        return [self._vector(text) for text in texts]

    def embed_query(self, text):
        return self._vector(text)


@pytest.mark.parametrize("preset,chapters", [("small", 5), ("medium", 50), ("large", 120)])
def test_preset_benchmarks_cover_operations_and_sizes(preset, chapters):
    report = benchmark_preset(preset, BenchmarkConfig(iterations=1, warmup=0,
                                                      rebuild_iterations=0),
                              embedder=ThemeEmbedder())
    assert report["scale"]["chapters"] == chapters
    assert report["scale"]["indexed_chunks"] > chapters
    assert report["metadata"]["schema_version"] >= 1
    assert report["metadata"]["embedding_model"] == ThemeEmbedder.model_name
    assert report["semantic_match"]["source_type"] in {"chapter", "lore", "event", "character_fact"}
    required = {
        "get_character", "get_relationship", "get_chapter", "get_recent_chapters",
        "get_timeline", "list_story_projects", "get_current_story_project",
        "scene_context_one", "scene_context_multi_lore", "exact_lore_search",
        "query_embedding", "semantic_local_scan", "semantic_search_top3",
        "semantic_search_top5", "semantic_search_top10", "load_current_draft",
        "draft_append", "draft_replace", "draft_autosave", "draft_status",
        "commit_chapter", "undo_last_commit", "project_switch_pair",
        "index_rebuild_cold", "service_open_first", "service_reopen_warm",
        "adapter_get_character",
    }
    assert required <= report["operations"].keys()
    for values in report["operations"].values():
        assert values["samples_ms"]
        assert all(math.isfinite(value) and value >= 0 for value in values["samples_ms"])
        assert values["min_ms"] <= values["median_ms"] <= values["max_ms"]


def test_existing_synthetic_project_is_copied_and_unrelated_project_untouched(tmp_path):
    registry = ProjectRegistry(tmp_path / "projects")
    synthetic = generate_story(GeneratorConfig(chapters=5, characters=5,
                                               relationships=4, words_per_chapter=45,
                                               project_name="safe-benchmark"), registry)
    original = registry.registered_database_path(synthetic["project_id"])
    other = generate_story(GeneratorConfig(chapters=1, characters=2,
                                           relationships=1, words_per_chapter=40,
                                           project_name="unrelated"), registry)
    unrelated = registry.registered_database_path(other["project_id"])
    selected_before = registry.current_project()["project"]["project_id"]
    before = (hashlib.sha256(original.read_bytes()).hexdigest(),
              hashlib.sha256(unrelated.read_bytes()).hexdigest())

    report = benchmark_project(synthetic["project_id"],
                               BenchmarkConfig(iterations=2, warmup=1,
                                               rebuild_iterations=0),
                               registry=registry, embedder=ThemeEmbedder())
    after = (hashlib.sha256(original.read_bytes()).hexdigest(),
             hashlib.sha256(unrelated.read_bytes()).hexdigest())
    assert report["project_id"] == synthetic["project_id"]
    assert before == after
    assert registry.current_project()["project"]["project_id"] == selected_before


def test_json_output_comparison_and_warning_format(tmp_path, monkeypatch, capsys):
    report = benchmark_preset("small", BenchmarkConfig(iterations=1, warmup=0,
                                                        rebuild_iterations=0),
                              embedder=ThemeEmbedder())
    monkeypatch.setattr("tools.benchmark_story_agent.benchmark_preset", lambda *_args, **_kwargs: report)
    output = tmp_path / "result.json"
    assert main(["--preset", "small", "--json", str(output), "--iterations", "1",
                 "--warmup", "0", "--rebuild-iterations", "0"]) == 0
    parsed = json.loads(output.read_text())
    assert parsed["format_version"] == 1
    assert parsed["reports"][0]["operations"]["get_character"]["median_ms"] >= 0
    baseline = tmp_path / "baseline.json"
    older = json.loads(output.read_text())
    older["reports"][0]["operations"]["get_character"]["median_ms"] /= 2
    baseline.write_text(json.dumps(older))
    assert compare_reports(report, older["reports"][0])["get_character"] == 100.0
    assert main(["--preset", "small", "--compare", str(baseline),
                 "--warn-percent", "50", "--iterations", "1", "--warmup", "0",
                 "--rebuild-iterations", "0"]) == 0
    assert "regression warning" in capsys.readouterr().out
    with pytest.raises(SystemExit):
        main(["--preset", "small", "--json", str(output), "--iterations", "1",
              "--warmup", "0", "--rebuild-iterations", "0"])


def test_non_synthetic_project_is_rejected(tmp_path):
    registry = ProjectRegistry(tmp_path / "projects")
    project = registry.create_project("Real story")
    with pytest.raises(ValueError, match="only marked synthetic"):
        benchmark_project(project["project_id"], BenchmarkConfig(iterations=1, warmup=0,
                                                                  rebuild_iterations=0),
                          registry=registry, embedder=ThemeEmbedder())
