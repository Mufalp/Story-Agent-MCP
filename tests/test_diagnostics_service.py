"""Diagnostics are bounded, read-only and never require embeddings or repair."""

import json
import sys
import asyncio
from pathlib import Path
import os

import pytest

import main
import mcp_server as mcp
from database import CURRENT_SCHEMA_VERSION, Database
from services import DiagnosticsService, NewStorySetup, ProjectRegistry, RetrievalService, StoryService, StoryWorkspaceService
from test_index_recovery import RecoveryEmbedder


def initialize(registry, name):
    project = registry.create_project(name)
    path = registry.registered_database_path(project["project_id"])
    story = StoryService(Database(path))
    workspace = StoryWorkspaceService(story)
    workspace.initialize_story(NewStorySetup(title=name, premise="A hidden stone", genre="Fantasy", tone="Quiet",
        setting_summary="A harbor", main_character_name="Mara", main_character_description="An archivist"))
    story.create_character("Ivo", "A sailor")
    mara, ivo = story.list_characters()
    story.update_relationship(mara.id, ivo.id, "allies", "Shared trust")
    workspace.append_to_draft(1, "Orders", "Mara refused the commander's orders.", "Mara distrusts authority.")
    workspace.mark_draft_ready()
    workspace.commit_current_draft([], [], continuity_reviewed=True)
    RetrievalService(story, RecoveryEmbedder()).rebuild()
    return project, story, workspace


@pytest.fixture
def project(tmp_path):
    registry = ProjectRegistry(tmp_path / "projects")
    metadata, story, workspace = initialize(registry, "Moon Gate")
    diagnostics = DiagnosticsService(registry.root, embedder=RecoveryEmbedder())
    return registry, metadata, story, workspace, diagnostics


def codes(result):
    return {issue["code"] for issue in result["warnings"] + result["errors"]}


def test_healthy_current_project_restart_and_valid_draft(project):
    registry, metadata, story, workspace, diagnostics = project
    workspace.append_to_draft(2, "Next", "Three autosaved scenes.")
    before = (registry.registry_path.read_bytes(), story.database.path.read_bytes())
    result = diagnostics.get_project_health()
    assert result["overall_status"] == "healthy" and result["safe_to_continue"]
    assert result["project"]["project_id"] == metadata["project_id"]
    assert result["project"]["story_title"] == "Moon Gate"
    assert result["schema"]["database_version"] == CURRENT_SCHEMA_VERSION
    assert result["canon"]["chapter_count"] == 1
    assert result["canon"]["broken_references"] == 0
    assert result["versioning"]["undo_available"]
    assert result["draft"]["active"] and result["draft"]["chapter_number"] == 2
    assert result["semantic_index"]["status"] == "fresh"
    assert result == DiagnosticsService(registry.root, embedder=RecoveryEmbedder()).get_project_health()
    assert before == (registry.registry_path.read_bytes(), story.database.path.read_bytes())


def test_lightweight_check_never_reads_chapter_bodies_vectors_or_models(project, monkeypatch):
    _, _, _, _, diagnostics = project
    def forbidden(*args, **kwargs):
        raise AssertionError("expensive read/model invoked")
    monkeypatch.setattr(RetrievalService, "_collect_chunks", forbidden)
    monkeypatch.setattr(RetrievalService, "_stored_digests", forbidden)
    monkeypatch.setattr(diagnostics.embedder, "embed_query", forbidden)
    monkeypatch.setattr(diagnostics.embedder, "embed_documents", forbidden)
    assert diagnostics.get_project_health()["overall_status"] == "healthy"


def test_stale_and_missing_index_are_nonfatal(project):
    _, _, story, _, diagnostics = project
    story.create_lore("Stone", "A hidden relic")
    result = diagnostics.get_project_health()
    assert result["overall_status"] == "degraded"
    assert "semantic_index_stale" in codes(result)
    assert result["warnings"][0]["recommended_action"] == "rebuild_semantic_index"
    with story.database.connect() as connection:
        for table in ("semantic_chunks", "semantic_index_manifest", "semantic_index_state"):
            connection.execute(f"DROP TABLE {table}")
    result = diagnostics.get_project_health()
    assert result["overall_status"] == "warning"
    assert "semantic_index_missing" in codes(result)
    assert result["safe_to_continue"]


@pytest.mark.parametrize("kind", ["relationship", "event", "fact"])
def test_broken_canonical_references(project, kind):
    _, _, story, _, diagnostics = project
    # Intentionally invalid disposable fixture, bypassing production FK enforcement.
    import sqlite3
    with sqlite3.connect(story.database.path) as connection:
        if kind == "relationship":
            connection.execute("UPDATE relationships SET target_character_id=99999")
        elif kind == "event":
            connection.execute("INSERT INTO story_events(description,event_at,chapter_id,created_at) VALUES('Bad event','2040-01-01',99999,'2040-01-01')")
        else:
            connection.execute("INSERT INTO character_facts(character_id,fact,created_at) VALUES(99999,'Bad fact','2040-01-01')")
    before = story.database.path.read_bytes()
    result = diagnostics.get_project_health()
    assert result["overall_status"] == "invalid" and not result["safe_to_continue"]
    assert result["canon"]["broken_references"] == 1
    assert "broken_references" in codes(result)
    assert before == story.database.path.read_bytes()


@pytest.mark.parametrize("offset", [-1, 1])
def test_schema_diagnostics_do_not_migrate_or_modify(project, offset):
    _, _, story, _, diagnostics = project
    with story.database.connect() as connection:
        connection.execute(f"PRAGMA user_version={CURRENT_SCHEMA_VERSION + offset}")
    before = story.database.path.read_bytes()
    result = diagnostics.get_project_health()
    assert result["overall_status"] == ("invalid" if offset > 0 else "warning")
    assert ("schema_too_new" if offset > 0 else "migration_required") in codes(result)
    assert not result["safe_to_continue"]
    assert before == story.database.path.read_bytes()


def test_version_history_empty_then_malformed_snapshot(project):
    _, _, story, _, diagnostics = project
    with story.database.connect() as connection:
        connection.execute("UPDATE canonical_versions SET snapshot_json='broken JSON'")
    result = diagnostics.get_project_health()
    assert "invalid_undo_snapshot" in codes(result)
    assert result["overall_status"] == "degraded"
    assert not result["versioning"]["undo_available"]
    with story.database.connect() as connection:
        connection.execute("DELETE FROM canon_commits")
        connection.execute("DELETE FROM canonical_versions")
    result = diagnostics.get_project_health()
    assert not result["versioning"]["undo_available"]
    assert result["versioning"]["latest_version_id"] is None


def test_draft_metadata_and_canonical_conflict(project):
    _, _, story, workspace, diagnostics = project
    workspace.append_to_draft(2, "Next", "Work in progress")
    story.create_chapter(2, "Unexpected canon", "A conflicting chapter.")
    with story.database.connect() as connection:
        connection.execute("UPDATE draft_chapters SET revision='bad' WHERE status='in_progress'")
    result = diagnostics.get_project_health()
    assert "invalid_draft_metadata" in codes(result)
    assert "draft_canon_conflict" in codes(result)


def test_multi_project_isolation_and_no_selection_change(project):
    registry, first, story, _, diagnostics = project
    second, other, _ = initialize(registry, "Other story")
    import sqlite3
    with sqlite3.connect(other.database.path) as connection:
        connection.execute("UPDATE relationships SET target_character_id=99999")
    registry.select_project(first["project_id"])
    assert diagnostics.get_project_health(second["project_id"])["overall_status"] == "invalid"
    assert diagnostics.get_project_health(first["project_id"])["overall_status"] == "healthy"
    assert registry.current_project()["project"]["project_id"] == first["project_id"]


def test_missing_registry_does_not_create_directories(tmp_path):
    root = tmp_path / "nonexistent"
    result = DiagnosticsService(root).get_project_health()
    assert "project_registry_missing" in codes(result)
    assert not root.exists()


def test_mcp_and_doctor_share_service_result(project, monkeypatch, capsys):
    registry, first, _, _, diagnostics = project
    monkeypatch.setenv("STORY_AGENT_PROJECTS_DIR", str(registry.root))
    # Production default model differs from this test-only provider; inject no model calls.
    monkeypatch.setattr(mcp, "DiagnosticsService", lambda *args, **kwargs: diagnostics)
    assert mcp.get_project_health() == diagnostics.get_project_health()
    monkeypatch.setattr(main, "DiagnosticsService", lambda *args, **kwargs: diagnostics)
    monkeypatch.setattr(sys, "argv", ["story-agent", "doctor", "--project-id", first["project_id"], "--json"])
    assert main.main() == 0
    assert json.loads(capsys.readouterr().out)["overall_status"] == "healthy"
    monkeypatch.setattr(sys, "argv", ["story-agent", "doctor"])
    assert main.main() == 0
    output = capsys.readouterr().out
    assert "Story-Agent Health" in output and "Status: HEALTHY" in output
    assert "No problems detected" in output


def test_deep_snapshot_shape_validation(project):
    _, _, story, _, diagnostics = project
    with story.database.connect() as connection:
        connection.execute('UPDATE canonical_versions SET snapshot_json=\'{"schema_version":1,"tables":{}}\'')
    assert diagnostics.get_project_health()["versioning"]["undo_available"]
    result = diagnostics.get_project_health(deep=True)
    assert "invalid_undo_snapshot" in codes(result)
    assert result["versioning"]["snapshot_validation"] == "full"


def test_health_tool_through_real_stdio_client(project):
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client

    registry, first, story, _, _ = project
    before = (registry.registry_path.read_bytes(), story.database.path.read_bytes())

    async def exercise():
        parameters = StdioServerParameters(command=sys.executable,
            args=[str(Path(mcp.__file__).resolve())],
            env={**os.environ, "STORY_AGENT_PROJECTS_DIR": str(registry.root)})
        async with stdio_client(parameters) as streams:
            async with ClientSession(*streams) as session:
                await session.initialize()
                tool = next(item for item in (await session.list_tools()).tools if item.name == "get_project_health")
                assert tool.annotations.readOnlyHint
                response = await session.call_tool("get_project_health", {"project_id": first["project_id"]})
                result = json.loads(response.content[0].text)
                assert result["project"]["project_id"] == first["project_id"]
                assert result["canon"]["chapter_count"] == 1
                # Test-only vector model differs from the production configuration.
                assert result["overall_status"] == "degraded"
                assert "semantic_index_invalid" in codes(result)
    asyncio.run(exercise())
    assert before == (registry.registry_path.read_bytes(), story.database.path.read_bytes())


def test_diagnostic_demonstration(project):
    import sqlite3
    from services.diagnostics_service import format_health

    _, _, story, _, diagnostics = project
    healthy = diagnostics.get_project_health()
    print(format_health(healthy))
    print("Structured health:", json.dumps(healthy))
    story.create_lore("Stone", "An additional ancient relic.")
    stale = diagnostics.get_project_health()
    assert stale["overall_status"] == "degraded"
    with sqlite3.connect(story.database.path) as connection:
        connection.execute("UPDATE relationships SET target_character_id=99999")
    broken = diagnostics.get_project_health()
    assert broken["overall_status"] == "invalid"
    print("Health transitions:", json.dumps({
        "healthy": healthy["overall_status"],
        "stale_index": {"status": stale["overall_status"], "recommendation": stale["warnings"][0]["recommended_action"]},
        "broken_reference": {"status": broken["overall_status"], "counts": broken["canon"]["broken_reference_counts"],
                             "safe_to_continue": broken["safe_to_continue"]},
    }))
