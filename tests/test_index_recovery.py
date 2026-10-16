"""Disposable derived-cache recovery; never downloads or loads an ML model."""

import sqlite3
import json
import sys

import pytest

from database import CURRENT_SCHEMA_VERSION, Database
from services import ProjectRegistry, RetrievalService, StoryService, StoryWorkspaceService
from services.retrieval_service import RetrievalConfigurationError


class RecoveryEmbedder:
    model_name = "recovery-concepts-v1"
    dimension = 2

    def embed_query(self, text):
        words = text.lower()
        return [float(any(word in words for word in ("authority", "commander", "officer"))),
                float(any(word in words for word in ("relic", "stone", "artifact")))]

    def embed_documents(self, texts):
        return [self.embed_query(text) for text in texts]


@pytest.fixture
def indexed(tmp_path):
    story = StoryService(Database(tmp_path / "story.db"))
    story.create_character("Mara", "An archivist")
    story.create_chapter(1, "Orders", "Mara refused the commander's order. " * 50)
    story.create_lore("Stone", "The red stone opens the sealed gate.")
    retrieval = RetrievalService(story, RecoveryEmbedder())
    retrieval.rebuild()
    return story, retrieval


def canon(story):
    return (story.list_characters(), story.list_chapters(), story.list_lore_entries(),
            StoryWorkspaceService(story).get_canon_revision())


def test_remove_entire_index_then_rebuild_and_restart(indexed):
    story, retrieval = indexed
    before = canon(story)
    with story.database.connect() as connection:
        for table in ("semantic_chunks", "semantic_index_state", "semantic_index_manifest"):
            connection.execute(f"DROP TABLE {table}")
    restarted = StoryService(Database(story.database.path))
    assert canon(restarted) == before
    retrieval = RetrievalService(restarted, RecoveryEmbedder())
    failed = retrieval.search("distrust of authority")
    assert failed["error"]["code"] == "semantic_index_missing"
    assert not failed["results"]
    retrieval.rebuild()
    assert retrieval.search("distrust of authority")["results"][0]["chapter_number"] == 1
    reopened = RetrievalService(StoryService(Database(story.database.path)), RecoveryEmbedder())
    assert reopened.status()["health"] == "fresh"
    assert canon(restarted) == before


@pytest.mark.parametrize("mutation", [
    "UPDATE semantic_index_manifest SET project_id='story_wrong'",
    "UPDATE semantic_index_manifest SET schema_version=0",
    "UPDATE semantic_index_manifest SET chunking_version=0",
    "UPDATE semantic_index_manifest SET index_version=0",
    "UPDATE semantic_index_manifest SET source_count=9999",
    "UPDATE semantic_index_state SET chunk_count=9999",
    "UPDATE semantic_index_state SET model_name='wrong-model'",
    "UPDATE semantic_index_state SET dimension=3",
    "UPDATE semantic_chunks SET source_id=999999",
    "UPDATE semantic_chunks SET embedding=x'0000'",
    "UPDATE semantic_chunks SET text='tampered passage'",
    "DELETE FROM semantic_chunks WHERE id=(SELECT MIN(id) FROM semantic_chunks)",
    "DELETE FROM semantic_index_manifest",
])
def test_corruption_is_detected_and_recoverable(indexed, mutation):
    story, retrieval = indexed
    before = canon(story)
    with story.database.connect() as connection:
        connection.execute(mutation)
    result = retrieval.search("authority")
    assert not result["ok"] and result["results"] == []
    assert result["error"]["rebuild_required"]
    assert result["index"]["health"] == "invalid"
    retrieval.rebuild()
    assert retrieval.status()["health"] == "fresh"
    assert retrieval.search("authority")["results"]
    assert canon(story) == before


def test_partial_build_is_not_searchable(indexed):
    story, retrieval = indexed
    with story.database.connect() as connection:
        connection.execute("UPDATE semantic_index_manifest SET build_complete=0")
    assert retrieval.status()["health"] == "building"
    assert retrieval.search("authority")["error"]["code"] == "semantic_index_building"
    retrieval.rebuild()
    assert retrieval.status()["build_complete"]


@pytest.mark.parametrize("failure", ["embedding", "promotion", "nan", "concurrent_write"])
def test_failed_rebuild_keeps_previous_cache(indexed, monkeypatch, failure):
    story, retrieval = indexed
    with story.database.connect() as connection:
        old = [tuple(row) for row in connection.execute("SELECT * FROM semantic_chunks ORDER BY id")]
        metadata = tuple(connection.execute("SELECT * FROM semantic_index_manifest").fetchone())
    if failure in ("embedding", "nan", "concurrent_write"):
        calls = 0
        original = retrieval.embedder.embed_documents

        def fail(texts):
            nonlocal calls
            calls += 1
            if failure == "nan":
                return [[float("nan"), 1.0] for _ in texts]
            if failure == "concurrent_write":
                story.create_lore("New canon", "Another relic")
                return original(texts)
            # Fail after a batch has already been staged.
            if calls == 2:
                raise RuntimeError("simulated embedding failure")
            return original(texts)

        # Ensure multiple batches without making a large project.
        from services.retrieval_service import EMBEDDING_BATCH_SIZE
        for number in range(2, EMBEDDING_BATCH_SIZE + 4):
            story.create_chapter(number, "Orders", "Mara refused the commander.")
        retrieval.rebuild()
        with story.database.connect() as connection:
            old = [tuple(row) for row in connection.execute("SELECT * FROM semantic_chunks ORDER BY id")]
            metadata = tuple(connection.execute("SELECT * FROM semantic_index_manifest").fetchone())
        monkeypatch.setattr(retrieval.embedder, "embed_documents", fail)
    else:
        original_sql = retrieval._cache_table_sql
        monkeypatch.setattr(retrieval, "_cache_table_sql", lambda table:
                            "CREATE TABLE semantic_index_manifest (id INTEGER)" if table == "semantic_index_manifest" else original_sql(table))
    with pytest.raises((RuntimeError, sqlite3.DatabaseError, RetrievalConfigurationError)):
        retrieval.rebuild()
    with story.database.connect() as connection:
        assert [tuple(row) for row in connection.execute("SELECT * FROM semantic_chunks ORDER BY id")] == old
        assert tuple(connection.execute("SELECT * FROM semantic_index_manifest").fetchone()) == metadata
    if failure == "concurrent_write":
        assert retrieval.status()["health"] == "stale"
        assert not retrieval.search("authority")["results"]
    else:
        assert retrieval.status()["health"] == "fresh"
        assert retrieval.search("authority")["results"]


def test_canon_writes_stale_but_drafts_do_not(indexed):
    story, retrieval = indexed
    workspace = StoryWorkspaceService(story)
    workspace.append_to_draft(2, "Next", "Provisional relic.")
    draft = workspace.get_current_draft()
    workspace.replace_current_draft("Rewritten provisional relic.", draft.revision)
    assert retrieval.status()["health"] == "fresh"
    workspace.mark_draft_ready()
    committed = workspace.commit_current_draft([], [], continuity_reviewed=True)
    assert retrieval.search("artifact")["error"]["code"] == "semantic_index_stale"
    retrieval.rebuild()
    assert retrieval.status()["indexed_canon_revision"] == committed["canon_revision"]
    workspace.undo_last_commit(committed["canonical_version_id"])
    assert not retrieval.search("artifact")["results"]
    retrieval.rebuild()
    assert all(result["chapter_number"] != 2 for result in retrieval.search("artifact")["results"])
    story.create_lore("Another stone", "A hidden relic")
    assert retrieval.status()["health"] == "stale"
    retrieval.rebuild()
    mara = story.get_character_by_name("Mara")
    story.add_character_fact(mara.id, "Distrusts officers.")
    assert retrieval.status()["health"] == "stale"


def test_model_configuration_mismatch(indexed):
    story, _ = indexed
    embedder = RecoveryEmbedder()
    embedder.model_name = "different-model"
    retrieval = RetrievalService(story, embedder)
    assert retrieval.status()["health"] == "invalid"
    retrieval.rebuild()
    assert retrieval.status()["health"] == "fresh"
    embedder.dimension = 3
    assert retrieval.status()["health"] == "invalid"


def test_v4_migration_requires_rebuild_without_changing_canon(indexed):
    story, _ = indexed
    before = canon(story)
    with story.database.connect() as connection:
        connection.execute("DROP TABLE semantic_index_manifest")
        connection.execute("PRAGMA user_version=4")
    reopened = StoryService(Database(story.database.path))
    assert canon(reopened) == before
    assert reopened.database.schema_status()["schema_version"] == CURRENT_SCHEMA_VERSION
    retrieval = RetrievalService(reopened, RecoveryEmbedder())
    assert retrieval.status()["rebuild_required"]
    retrieval.rebuild()
    assert retrieval.status()["health"] == "fresh"


def test_rebuilding_one_registered_project_does_not_touch_other(tmp_path):
    registry = ProjectRegistry(tmp_path / "projects")
    projects = []
    for name in ("A", "B"):
        project = registry.create_project("[SYNTHETIC TEST] " + name)
        story = StoryService(Database(registry.registered_database_path(project["project_id"])))
        story.create_chapter(1, name, "The commander refused the red stone.")
        retrieval = RetrievalService(story, RecoveryEmbedder())
        retrieval.rebuild()
        assert retrieval.status()["project_id"] == project["project_id"]
        projects.append((story, retrieval))
    before = projects[1][0].database.path.read_bytes()
    projects[0][1].rebuild()
    assert projects[1][0].database.path.read_bytes() == before
    assert projects[1][1].status()["health"] == "fresh"


def test_unreadable_cache_metadata_can_be_rebuilt(indexed):
    story, retrieval = indexed
    before = canon(story)
    with story.database.connect() as connection:
        connection.execute("DROP TABLE semantic_index_manifest")
        connection.execute("CREATE TABLE semantic_index_manifest (id INTEGER, nonsense TEXT)")
        connection.execute("INSERT INTO semantic_index_manifest VALUES (1, 'broken')")
    reopened = StoryService(Database(story.database.path))
    assert canon(reopened) == before
    assert retrieval.status()["health"] == "invalid"
    retrieval.rebuild()
    assert retrieval.status()["health"] == "fresh"


def test_registered_project_cli_rebuild_does_not_switch_or_open_default(tmp_path, monkeypatch, capsys):
    import main

    registry = ProjectRegistry(tmp_path / "projects")
    first = registry.create_project("[SYNTHETIC TEST] selected")
    target = registry.create_project("[SYNTHETIC TEST] target")
    registry.select_project(first["project_id"])
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("STORY_AGENT_PROJECTS_DIR", str(registry.root))
    monkeypatch.setattr(main, "FastEmbedder", lambda *args, **kwargs: RecoveryEmbedder())
    monkeypatch.setattr(sys, "argv", ["story-agent", "search-index-rebuild", "--project-id", target["project_id"]])
    assert main.main() == 0
    receipt = json.loads(capsys.readouterr().out)
    assert receipt["project_id"] == target["project_id"]
    monkeypatch.setattr(sys, "argv", ["story-agent", "search-index-status", "--project-id", target["project_id"]])
    assert main.main() == 0
    assert json.loads(capsys.readouterr().out)["health"] == "fresh"
    assert registry.current_project()["project"]["project_id"] == first["project_id"]
    assert not (tmp_path / "data" / "story_agent.db").exists()
