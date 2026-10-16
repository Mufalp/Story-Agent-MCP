import json
import os
import sqlite3
from time import perf_counter
from datetime import datetime, timezone

import pytest

import mcp_server as mcp
from database import CURRENT_SCHEMA_VERSION, Database, DatabaseSchemaError
from services import DiagnosticsService, FastEmbedder, ProjectRegistry, RetrievalService, StoryService, StoryWorkspaceService
from services.retrieval_service import MAX_EXCERPT_CHARACTERS, RetrievalConfigurationError
from services.workflow_service import (
    PendingCharacterFact, PendingEvent, PendingLore, PendingNewCharacter, PendingRelationship,
)

from .conftest import RegressionEmbedder, backup_database, canon_dump, file_digest


pytestmark = pytest.mark.long_story


def prepare_commit(case):
    story, workspace, _ = case.services()
    number = case.chapters + 1
    text = "At Wartide, Arrival_001 discovered a buried amulet and trusted the new guide."
    workspace.append_to_draft(number, "Wartide return", text, "A guide reveals the Wartide relic.")
    proposals = [
        PendingNewCharacter(type="new_character", name="WartideGuide", description="Keeper of the amulet.", evidence="guide"),
        PendingCharacterFact(type="character_fact", character="Arrival_001", fact="Knows: Wartide holds the amulet.", evidence="amulet"),
        PendingCharacterFact(type="character_fact", character="WartideGuide", fact="Knows: the archive route.", evidence="guide"),
        PendingRelationship(type="relationship", character_a="Arrival_001", character_b="Character_001",
                            relationship_type="reconciled", description="They agree to follow the guide.", evidence="trusted"),
        PendingLore(type="lore", topic="Wartide amulet", content="The Wartide relic opens the southern gate.", evidence="amulet"),
        PendingEvent(type="event", description="Arrival_001 discovers the Wartide amulet.",
                     event_at=datetime(2041, 1, 1, tzinfo=timezone.utc), character_name="Arrival_001", evidence="discovered"),
        PendingEvent(type="event", description="WartideGuide reveals the archive route.",
                     event_at=datetime(2041, 1, 2, tzinfo=timezone.utc), character_name="WartideGuide", evidence="guide"),
        PendingLore(type="lore", topic="Provisional moon palace", content="Unapproved palace detail.", evidence="guide"),
    ]
    saved = workspace.save_pending_changes(proposals)
    accepted = [entry["id"] for entry in saved["changes"][:-1]]
    rejected = [saved["changes"][-1]["id"]]
    workspace.mark_draft_ready()
    return accepted, rejected


def assert_sources(story, results):
    for item in results:
        source_type, source_id = item["source_type"], item["source_id"]
        with story.database.connect() as connection:
            table = {"chapter": "chapters", "event": "story_events", "lore": "lore_entries", "character_fact": "character_facts"}[source_type]
            row = connection.execute(f"SELECT * FROM {table} WHERE id = ?", (source_id,)).fetchone()
            assert row is not None
            if source_type == "chapter":
                assert item["chapter_number"] == row["number"]
                assert item["metadata"]["title"] == row["title"]
            if source_type == "event" and row["chapter_id"]:
                assert item["chapter_number"] == story.get_chapter(row["chapter_id"]).number
        assert len(item["excerpt"]) <= MAX_EXCERPT_CHARACTERS
        assert item["metadata"]["content_hash"]


def assert_receipt_matches_canon(story, receipt):
    chapter = story.get_chapter_by_number(receipt["chapter_number"])
    assert chapter.summary == receipt["chapter_summary"]
    delta = receipt["canon_delta"]
    events = story.get_timeline_events(chapter.number, chapter.number)
    assert sorted(event.description for event in events) == sorted(
        item["description"] for item in delta["events"]
    )
    for item in delta["character_facts"]:
        character = story.get_character_by_name(item["character"])
        assert [fact.fact for fact in story.list_character_facts(character.id)].count(item["fact"]) == 1
    for item in delta["relationship_changes"]:
        first = story.get_character_by_name(item["character_a"])
        second = story.get_character_by_name(item["character_b"])
        relationship = story.get_relationship(min(first.id, second.id), max(first.id, second.id))
        assert relationship.relationship_type == item["relationship_type"]
        assert relationship.description == item["description"]
    for item in delta["lore_changes"]:
        entries = [entry for entry in story.search_lore(item["topic"]) if entry.title == item["topic"]]
        assert len(entries) == 1
        assert entries[0].content == item["content"]
    for item in delta["new_characters"]:
        assert story.get_character_by_name(item["name"]).description == item["description"]


def test_old_character_retrieval_and_latest_relationship(long_story, monkeypatch):
    story, _, retrieval = long_story.services()
    monkeypatch.setattr(mcp, "_database_path", lambda: long_story.path)
    for number in long_story.introductions:
        name = f"Arrival_{number:03d}"
        direct = story.get_character_by_name(name)
        result = mcp.get_character(name)
        assert direct.description == result["description"]
        assert f"chapter {number}" in result["description"]
        assert len(result["facts"]) == 11
        assert all(fact.startswith(name) for fact in result["facts"])
        assert any("later learned" in fact for fact in result["facts"])
        events = mcp.get_timeline(number, number)["events"]
        assert any(event["description"] == f"{name} enters the story." for event in events)
    first = story.get_character_by_name("Arrival_001")
    other = story.get_character_by_name("Character_001")
    assert story.get_relationship(min(first.id, other.id), max(first.id, other.id)).relationship_type == "enemies"
    assert mcp.get_relationship("Character_001", "Arrival_001")["relationship_type"] == "enemies"
    before = file_digest(long_story.path)
    for chapter, query in zip(long_story.transitions,
                              ("Oldford trusted ally", "Oldford suspected betrayal", "Oldford hostile feud")):
        result = retrieval.search(query, limit=10, source_types=["event"])
        assert any(item["chapter_number"] == chapter for item in result["results"])
        assert_sources(story, result["results"])
    assert file_digest(long_story.path) == before
    story.update_relationship(other.id, first.id, "enemies", "No change in hostility.")
    story.update_relationship(first.id, other.id, "enemies", "No change in hostility.")
    with story.database.connect() as connection:
        assert connection.execute(
            "SELECT COUNT(*) FROM relationships WHERE (source_character_id=? AND target_character_id=?) OR (source_character_id=? AND target_character_id=?)",
            (first.id, other.id, other.id, first.id),
        ).fetchone()[0] == 1


def test_old_events_paraphrases_and_authoritative_canon(long_story):
    story, _, retrieval = long_story.services()
    original = canon_dump(long_story.path)
    result = mcp.get_timeline_result(story, 2, 2)
    assert any("Oldford" in event["description"] for event in result["events"])
    query = "Oldford ancient amulet cache"
    assert all(query not in event.description for event in story.get_timeline_events())
    for limit in (3, 5, 10):
        result = retrieval.search(query, limit=limit, source_types=["event", "chapter"])
        assert 0 < len(result["results"]) <= limit
        assert any(item["chapter_number"] == 2 for item in result["results"])
        assert_sources(story, result["results"])
    for query, chapter in (("Oldford sibling inheritance dispute", 2),
                           ("Oldford forbidden spell", 2), ("Oldford political treachery", 2),
                           ("Oldford rebellion against officers", 1)):
        assert all(query not in event.description for event in story.get_timeline_events())
        found = retrieval.search(query, limit=10, source_types=["event"])
        assert any(item["chapter_number"] == chapter for item in found["results"])
        assert_sources(story, found["results"])
    # Earlier trust is retrievable history; current structured state is enemies.
    history = retrieval.search("Oldford trusted loyal ally", source_types=["event"], limit=5)
    assert any(item["chapter_number"] == long_story.transitions[0] for item in history["results"])
    assert mcp.get_relationship_result(story, "Arrival_001", "Character_001")["relationship_type"] == "enemies"
    assert canon_dump(long_story.path) == original


def test_bounded_scene_context_and_stable_shape(long_story, monkeypatch):
    story, workspace, _ = long_story.services()
    monkeypatch.setattr(mcp, "_database_path", lambda: long_story.path)
    names = ["Arrival_001", "Character_001", f"Arrival_{long_story.introductions[-1]:03d}"]
    context = mcp.get_scene_context(names, long_story.chapters, 3, ["Artifact"])
    assert context["canon_revision"] == workspace.get_canon_revision()
    assert set(context) == {"request", "characters", "missing_characters", "relationships", "chapters", "timeline", "lore", "limits", "canon_revision"}
    assert len(context["characters"]) == 3
    assert all(len(character["facts"]) <= 6 for character in context["characters"])
    assert all(character["facts_truncated"] for character in context["characters"])
    assert len(context["relationships"]) == 3
    assert len(context["chapters"]["items"]) == 3
    assert {item["number"] for item in context["chapters"]["items"]} == set(range(long_story.chapters - 2, long_story.chapters + 1))
    assert all(len(item["content_excerpt"]) <= 1200 for item in context["chapters"]["items"])
    assert len(context["timeline"]["events"]) <= 12
    assert context["timeline"]["events_truncated"]
    assert len(context["lore"][0]["matches"]) <= 3
    assert len(json.dumps(context)) < 25_000


def test_draft_autosave_restart_rewrite_discard_recreate(long_story):
    story, workspace, _ = long_story.services()
    before = canon_dump(long_story.path)
    revision = workspace.get_canon_revision()
    number = long_story.chapters + 1
    for chunk in ("First scene.", "Second scene.", "Third scene."):
        workspace.append_to_draft(number, "Next", chunk, "Three scenes.")
    reopened = StoryWorkspaceService(StoryService(Database(long_story.path)))
    draft = reopened.get_current_draft()
    assert draft.content == "First scene.\n\nSecond scene.\n\nThird scene."
    replaced = reopened.replace_current_draft("Revised three scenes.", draft.revision)
    with pytest.raises(ValueError, match="draft revision conflict"):
        reopened.replace_current_draft("Stale overwrite.", draft.revision)
    assert reopened.get_current_draft().content == replaced.content
    reopened.save_pending_changes([PendingCharacterFact(type="character_fact", character="Arrival_001",
                                                       fact="Discarded proposed fact.", evidence="Revised")])
    discarded = reopened.discard_current_draft()
    assert reopened.get_current_draft() is None
    reopened.append_to_draft(number, "Restarted", "A fresh draft.")
    fresh = reopened.get_current_draft()
    assert fresh.revision > discarded.revision
    assert reopened.list_pending_changes() == []
    assert story.get_chapter_by_number(number) is None
    assert reopened.get_canon_revision() == revision
    assert canon_dump(long_story.path) == before


def test_commit_undo_recommit_and_full_restarts(long_story):
    story, workspace, retrieval = long_story.services()
    baseline = canon_dump(long_story.path)
    revision = workspace.get_canon_revision()
    accepted, rejected = prepare_commit(long_story)
    receipt = workspace.commit_current_draft(accepted, rejected, continuity_reviewed=True)
    assert receipt["canon_revision"] == revision + 1
    assert receipt["chapter_number"] == long_story.chapters + 1
    assert receipt["applied_change_counts"] == {"event": 2, "character_fact": 2, "relationship": 1, "lore": 1, "new_character": 1}
    assert len(receipt["canon_delta"]["events"]) == 2
    assert len(receipt["canon_delta"]["character_facts"]) == 2
    assert_receipt_matches_canon(story, receipt)
    assert story.search_lore("Provisional moon palace") == []
    assert workspace.get_recent_canon_changes()["changes"][0]["canon_delta"] == receipt["canon_delta"]
    assert retrieval.status()["state"] == "stale"
    assert retrieval.search("Wartide relic")["results"] == []
    retrieval.rebuild()
    assert any(item["chapter_number"] == long_story.chapters + 1
               for item in retrieval.search("Wartide ancient amulet", limit=10)["results"])
    # Restart after commit: receipts, ordering, canon and index survive.
    story, workspace, retrieval = long_story.services()
    assert workspace.get_canon_revision() == receipt["canon_revision"]
    assert [chapter.number for chapter in story.list_chapters()] == list(range(1, long_story.chapters + 2))
    assert retrieval.status()["state"] == "ready"
    assert workspace.get_story_versions()["versions"][0]["version_id"] == receipt["canonical_version_id"]
    assert canon_dump(long_story.path)["chapters"][:-1] == baseline["chapters"]
    undone = workspace.undo_last_commit(receipt["canonical_version_id"])
    assert undone["canon_revision"] == receipt["canon_revision"] + 1
    # Restart after undo: compare every canonical row with the full baseline.
    story, workspace, retrieval = long_story.services()
    assert canon_dump(long_story.path) == baseline
    assert workspace.get_recent_canon_changes()["changes"] == []
    assert retrieval.search("Wartide ancient amulet")["results"] == []
    assert retrieval.status()["state"] == "unbuilt"
    assert Database(long_story.path).schema_status()["schema_version"] == CURRENT_SCHEMA_VERSION
    retrieval.rebuild()
    assert all("Wartide" not in item["excerpt"]
               for item in retrieval.search("Wartide ancient amulet")["results"])
    accepted, rejected = prepare_commit(long_story)
    again = workspace.commit_current_draft(accepted, rejected, continuity_reviewed=True)
    assert again["canon_revision"] == undone["canon_revision"] + 1
    assert again["canonical_version_id"] > receipt["canonical_version_id"]
    assert again["canon_delta"] == receipt["canon_delta"]
    assert_receipt_matches_canon(story, again)
    assert len(workspace.get_recent_canon_changes()["changes"]) == 1
    assert len(story.get_timeline_events(long_story.chapters + 1, long_story.chapters + 1)) == 2
    assert len(story.search_lore("Wartide amulet")) == 1
    assert len([character for character in story.list_characters() if character.name == "WartideGuide"]) == 1
    retrieval.rebuild()
    assert any(item["chapter_number"] == long_story.chapters + 1
               for item in retrieval.search("Wartide ancient amulet", limit=10)["results"])


def test_failed_commit_preserves_entire_large_canon(large_story):
    story, workspace, retrieval = large_story.services()
    before = canon_dump(large_story.path)
    revision = workspace.get_canon_revision()
    workspace.append_to_draft(121, "Failure", "An unapproved character appears.")
    saved = workspace.save_pending_changes([
        PendingLore(type="lore", topic="Must roll back", content="Temporary lore.", evidence="appears"),
        PendingEvent(type="event", description="Must roll back event.", event_at=datetime(2041, 1, 1, tzinfo=timezone.utc),
                     character_name="MissingCharacter", evidence="character"),
    ])
    workspace.mark_draft_ready()
    with pytest.raises((LookupError, ValueError), match="MissingCharacter"):
        workspace.commit_current_draft([item["id"] for item in saved["changes"]], [], continuity_reviewed=True)
    assert canon_dump(large_story.path) == before
    assert workspace.get_canon_revision() == revision
    assert workspace.get_recent_canon_changes()["changes"] == []
    assert workspace.get_story_versions()["versions"] == []
    assert retrieval.status()["state"] == "ready"


def test_two_large_projects_isolate_tools_drafts_undo_and_deletion(story_catalog, tmp_path, monkeypatch):
    registry = ProjectRegistry(tmp_path / "projects")
    projects = []
    paths = []
    for seed in (42, 99):
        base = story_catalog.get("long_story_120", seed)
        project = registry.create_project(f"[SYNTHETIC TEST] isolated-{seed}")
        path = registry.registered_database_path(project["project_id"])
        backup_database(base.path, path)
        RetrievalService(StoryService(Database(path)), RegressionEmbedder()).rebuild()
        projects.append(project)
        paths.append(path)
    monkeypatch.setenv("STORY_AGENT_PROJECTS_DIR", str(registry.root))
    monkeypatch.setattr(mcp, "FastEmbedder", RegressionEmbedder)
    for index, marker in enumerate(("amberseal", "violetseal")):
        mcp.select_story_project(projects[index]["project_id"])
        assert marker in " ".join(mcp.get_character("Character_001")["facts"])
        assert f"seed {(42, 99)[index]}" in mcp.get_character("Arrival_095")["description"]
        found = mcp.semantic_search_story(marker, 5, ["lore"])
        assert found["results"] and all(marker in item["excerpt"] for item in found["results"])
        foreign = ("violetseal", "amberseal")[index]
        assert mcp.semantic_search_story(foreign, 5, ["lore"])["results"] == []
        mcp.append_to_draft(121, "Isolated", f"Draft belongs to {marker}.")
    selected = ProjectRegistry(registry.root).current_project()["project"]["project_id"]
    assert selected == projects[1]["project_id"]
    untouched = file_digest(paths[1])
    mcp.select_story_project(projects[0]["project_id"])
    assert "amberseal" in mcp.get_current_draft()["draft"]["recent_excerpt"]
    base = story_catalog.get("long_story_120")
    from .conftest import StoryCase
    case = StoryCase(base.name, paths[0], 120, base.introductions, base.transitions, 42)
    accepted, rejected = prepare_commit(case)
    commit = mcp.commit_draft(accepted, rejected, True)
    assert commit["ok"]
    assert mcp.undo_last_commit(commit["canonical_version_id"])["ok"]
    assert file_digest(paths[1]) == untouched
    result = mcp.delete_story_project(projects[0]["project_id"], projects[0]["display_name"], True)
    assert result["ok"]
    assert not paths[0].exists()
    assert file_digest(paths[1]) == untouched
    mcp.select_story_project(projects[1]["project_id"])
    assert "violetseal" in mcp.get_current_draft()["draft"]["recent_excerpt"]
    assert mcp.get_chapter(120)["found"]


def test_large_v3_migration_preserves_drafts_commits_and_index(large_story):
    story, workspace, retrieval = large_story.services()
    accepted, rejected = prepare_commit(large_story)
    receipt = workspace.commit_current_draft(accepted, rejected, continuity_reviewed=True)
    workspace.append_to_draft(122, "After migration", "An autosaved future scene.")
    retrieval.rebuild()
    before = canon_dump(large_story.path)
    before_revision = workspace.get_canon_revision()
    with sqlite3.connect(large_story.path) as connection:
        connection.execute("DROP INDEX idx_canon_commits_chapter_active")
        connection.execute("PRAGMA user_version = 3")
    story, workspace, retrieval = large_story.services()
    assert canon_dump(large_story.path) == before
    assert workspace.get_canon_revision() == before_revision
    assert workspace.get_current_draft().content == "An autosaved future scene."
    assert workspace.get_recent_canon_changes()["changes"][0]["commit_id"] == receipt["commit_id"]
    assert retrieval.status()["rebuild_required"]  # v5 introduces the manifest
    retrieval.rebuild()
    assert retrieval.status()["health"] == "fresh"
    assert len(story.list_chapters()) == 121
    assert Database(large_story.path).schema_status()["schema_version"] == CURRENT_SCHEMA_VERSION
    backups = list(large_story.path.parent.glob("*.schema-v3.*.bak"))
    assert len(backups) == 1
    large_story.services()
    assert len(list(large_story.path.parent.glob("*.schema-v3.*.bak"))) == 1
    workspace.undo_last_commit(receipt["canonical_version_id"])
    assert len(story.list_chapters()) == 120
    assert workspace.get_current_draft().chapter_number == 122
    assert Database(large_story.path).schema_status()["schema_version"] == CURRENT_SCHEMA_VERSION


@pytest.mark.parametrize("corruption", ["relationship", "event", "metadata"])
def test_broken_canonical_references_are_detected_without_repair(large_story, corruption):
    with sqlite3.connect(large_story.path) as connection:
        if corruption == "relationship":
            connection.execute("UPDATE relationships SET target_character_id=999999 WHERE id=(SELECT MIN(id) FROM relationships)")
        elif corruption == "event":
            connection.execute("UPDATE story_events SET chapter_id=999999 WHERE id=(SELECT MIN(id) FROM story_events)")
        else:
            connection.execute("UPDATE story_metadata SET title='' WHERE id=1")
    before = file_digest(large_story.path)
    with pytest.raises(DatabaseSchemaError) as failure:
        StoryService(Database(large_story.path))
    assert failure.value.code == "schema_invalid"
    assert file_digest(large_story.path) == before


def test_corrupt_semantic_source_is_reported_and_never_returned(large_story):
    story, _, retrieval = large_story.services()
    before = canon_dump(large_story.path)
    with story.database.connect() as connection:
        connection.execute("UPDATE semantic_chunks SET source_id=999999 WHERE source_type='event' AND text LIKE '%buried the red stone%'")
    assert retrieval.status()["state"] == "invalid"
    assert retrieval.search("Oldford relic cache")["results"] == []
    assert canon_dump(large_story.path) == before


def test_stale_context_guard_capability_is_explicit():
    pytest.skip("Canon-revision compare-and-set writes are not implemented; draft revisions and stale indexes are covered separately.")


def test_long_story_health_is_read_only_and_metadata_bounded(long_story, record_property):
    before = file_digest(long_story.path)
    diagnostics = DiagnosticsService(database_path=long_story.path, embedder=RegressionEmbedder())
    started = perf_counter()
    result = diagnostics.get_project_health()
    elapsed = perf_counter() - started
    record_property("diagnostics_seconds", round(elapsed, 4))
    assert result["overall_status"] == "healthy"
    assert result["canon"]["chapter_count"] == long_story.chapters
    assert result["canon"]["broken_references"] == 0
    assert result["semantic_index"]["status"] == "fresh"
    assert result["semantic_index"]["validation_level"] == "metadata"
    assert len(json.dumps(result)) < 5000
    assert file_digest(long_story.path) == before
    # A generous regression guard, not a production SLA.
    assert elapsed < 10


def test_large_index_removal_and_recovery(long_story, record_property):
    story, workspace, retrieval = long_story.services()
    before = canon_dump(long_story.path)
    query = "Oldford ancient amulet cache"
    assert any(item["chapter_number"] == 2 for item in retrieval.search(query, limit=10)["results"])
    with story.database.connect() as connection:
        for table in ("semantic_chunks", "semantic_index_state", "semantic_index_manifest"):
            connection.execute(f"DROP TABLE {table}")
    story, workspace, retrieval = long_story.services()
    assert retrieval.search(query)["error"]["code"] == "semantic_index_missing"
    started = perf_counter()
    rebuilt = retrieval.rebuild()
    record_property("rebuild_seconds", round(perf_counter() - started, 4))
    assert rebuilt["indexed_canon_revision"] == workspace.get_canon_revision()
    status = retrieval.status()
    assert status["health"] == "fresh"
    assert status["indexed_revision"] == status["canonical_revision"]
    assert status["indexed_canon_revision"] == status["current_canon_revision"]
    results = retrieval.search(query, limit=10)["results"]
    assert any(item["chapter_number"] == 2 for item in results)
    assert_sources(story, results)
    assert canon_dump(long_story.path) == before


@pytest.mark.local_embedding
@pytest.mark.skipif(
    os.environ.get("STORY_AGENT_TEST_LOCAL_EMBEDDINGS") != "1",
    reason="Real-model check is opt-in on memory-constrained hosts (STORY_AGENT_TEST_LOCAL_EMBEDDINGS=1).",
)
def test_cached_local_model_recovers_old_paraphrase(large_story):
    embedder = FastEmbedder(allow_download=False)
    try:
        embedder.embed_query("Oldford hidden amulet")
    except RetrievalConfigurationError:
        pytest.skip("Optional local embedding model is not cached; no download attempted.")
    story, _, _ = large_story.services()
    retrieval = RetrievalService(story, embedder)
    retrieval.rebuild()
    query = "Oldford ancient amulet concealed underneath the archive floor"
    assert query not in story.get_chapter_by_number(2).content
    result = retrieval.search(query, limit=10, source_types=["chapter", "event"])
    assert any(item["chapter_number"] == 2 for item in result["results"])
    assert_sources(story, result["results"])
