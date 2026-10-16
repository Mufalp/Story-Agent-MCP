"""Native backup round trips and hostile/failed imports are disposable tests."""

import hashlib
import json
import sqlite3
import stat
import sys
import zipfile
from datetime import datetime, timezone

import pytest

import main
from database import CURRENT_SCHEMA_VERSION, Database
from services import (BackupError, DiagnosticsService, NewStorySetup, ProjectRegistry,
                      RetrievalService, StoryBackupService, StoryService, StoryWorkspaceService)
from services.workflow_service import PendingCharacterFact, PendingEvent, PendingLore, PendingRelationship
from test_index_recovery import RecoveryEmbedder


def canon(story):
    with story.database.connect() as connection:
        return {table: [tuple(row) for row in connection.execute(f"SELECT * FROM {table} ORDER BY id")]
                for table in ("story_metadata", "characters", "character_facts", "relationships",
                              "chapters", "story_events", "lore_entries", "canon_state",
                              "draft_chapters", "pending_story_changes", "canonical_versions", "canon_commits")}


@pytest.fixture
def package(tmp_path):
    root = tmp_path / "original"
    registry = ProjectRegistry(root)
    project = registry.create_project("Moon Gate")
    story = StoryService(Database(registry.registered_database_path(project["project_id"])))
    workspace = StoryWorkspaceService(story)
    workspace.initialize_story(NewStorySetup(title="Moon Gate", premise="A sealed gate", genre="Fantasy", tone="Quiet",
        setting_summary="A harbor", main_character_name="Mara", main_character_description="An archivist"))
    ivo = story.create_character("Ivo", "A sailor")
    mara = story.get_character_by_name("Mara")
    story.update_relationship(mara.id, ivo.id, "rivals", "A disputed chart")
    story.add_character_fact(mara.id, "Keeps a star chart.")
    story.create_lore("Old harbor", "The harbor is ancient.")
    workspace.append_to_draft(1, "Orders", "Mara refused the commander and found the red stone.", "A stone is found.")
    saved = workspace.save_pending_changes([
        PendingEvent(type="event", description="Mara finds the red stone.", event_at=datetime(2040,1,2,tzinfo=timezone.utc),
                     character_name="Mara", evidence="found"),
        PendingCharacterFact(type="character_fact", character="Mara", fact="Knows the stone opens the gate.", evidence="stone"),
        PendingRelationship(type="relationship", character_a="Mara", character_b="Ivo", relationship_type="allies",
                            description="They trust each other.", evidence="trust"),
        PendingLore(type="lore", topic="Red stone", content="The relic opens a sealed gate.", evidence="stone"),
    ])
    workspace.mark_draft_ready()
    workspace.commit_current_draft([item["id"] for item in saved["changes"]], [], continuity_reviewed=True)
    workspace.append_to_draft(2, "Next", "An unfinished scene.", "A provisional plan.")
    workspace.append_to_draft(2, "Next", "A second scene.")
    workspace.save_pending_changes([PendingCharacterFact(type="character_fact", character="Mara",
        fact="A provisional discovery.", evidence="unfinished")])
    RetrievalService(story, RecoveryEmbedder()).rebuild()
    output = tmp_path / "story.zip"
    before = canon(story)
    source_bytes = story.database.path.read_bytes()
    StoryBackupService(root, embedder=RecoveryEmbedder()).create_backup(output)
    assert source_bytes == story.database.path.read_bytes()
    return output, registry, project, story, workspace, before


def rewrite(package, tmp_path, *, manifest_change=None, db_change=None, extra=None, omit=None):
    original = package[0]
    with zipfile.ZipFile(original) as archive:
        manifest = json.loads(archive.read("manifest.json"))
        database = archive.read("story.sqlite")
    if db_change:
        staged = tmp_path / "modified.sqlite"
        staged.write_bytes(database)  # Test-only binary fixture manipulation.
        with sqlite3.connect(staged) as connection:
            db_change(connection)
        database = staged.read_bytes()
        manifest["checksums"]["story.sqlite"] = hashlib.sha256(database).hexdigest()
    if manifest_change:
        manifest_change(manifest)
    target = tmp_path / "modified.zip"
    with zipfile.ZipFile(target, "w") as archive:
        if omit != "manifest.json":
            archive.writestr("manifest.json", json.dumps(manifest))
        if omit != "story.sqlite":
            archive.writestr("story.sqlite", database)
        if extra:
            archive.writestr(*extra)
    return target


def test_complete_round_trip_index_draft_history_and_restart(package, tmp_path):
    archive, source, original, _, workspace, before = package
    root = tmp_path / "restored"
    result = StoryBackupService(root, embedder=RecoveryEmbedder()).import_backup(archive)
    registry = ProjectRegistry(root)
    identifier = result["project"]["project_id"]
    assert identifier != original["project_id"]
    assert registry.selected_project_id() is None
    story = StoryService(Database(registry.registered_database_path(identifier)))
    restored = StoryWorkspaceService(story)
    assert canon(story) == before
    assert restored.get_current_draft().revision == workspace.get_current_draft().revision
    assert story.get_chapter_by_number(2) is None
    assert result["health_status"] == "warning" and result["semantic_index_status"] == "missing"
    retrieval = RetrievalService(story, RecoveryEmbedder())
    assert retrieval.search("authority")["error"]["code"] == "semantic_index_missing"
    retrieval.rebuild()
    assert any(item["chapter_number"] == 1 for item in retrieval.search("authority")["results"])
    assert DiagnosticsService(root, embedder=RecoveryEmbedder()).get_project_health(identifier)["overall_status"] == "healthy"
    registry.select_project(identifier)
    assert story.get_character_by_name("Mara").description == "An archivist"
    assert story.get_timeline_events(1,1)[0].description == "Mara finds the red stone."
    assert ProjectRegistry(root).selected_project_id() == identifier
    versions = restored.get_story_versions()["versions"]
    restored.undo_last_commit(versions[0]["version_id"])
    assert story.get_chapter_by_number(1) is None
    assert restored.get_current_draft().chapter_number == 2
    assert not retrieval.search("artifact")["results"]
    assert before == canon(package[3])


def test_name_conflicts_and_existing_selection_are_preserved(package):
    archive, registry, original, story, _, _ = package
    baseline = story.database.path.read_bytes()
    backups = StoryBackupService(registry.root, embedder=RecoveryEmbedder())
    first = backups.import_backup(archive, rebuild_index=True)
    second = backups.import_backup(archive)
    assert first["project"]["display_name"] == "Moon Gate (Imported)"
    assert second["project"]["display_name"] == "Moon Gate (Imported 2)"
    assert len({original["project_id"], first["project"]["project_id"], second["project"]["project_id"]}) == 3
    assert registry.selected_project_id() == original["project_id"]
    assert story.database.path.read_bytes() == baseline
    assert first["health_status"] == "healthy"


def test_older_schema_migrates_only_temporary_copy(package, tmp_path):
    changed = rewrite(package, tmp_path, manifest_change=lambda manifest: manifest.update(schema_version=4),
                      db_change=lambda connection: connection.execute("PRAGMA user_version=4"))
    baseline = changed.read_bytes()
    result = StoryBackupService(tmp_path / "restored", embedder=RecoveryEmbedder()).import_backup(changed)
    assert result["migration_performed"]
    registry = ProjectRegistry(tmp_path / "restored")
    story = StoryService(Database(registry.registered_database_path(result["project"]["project_id"])))
    assert story.database.schema_status()["schema_version"] == CURRENT_SCHEMA_VERSION
    assert canon(story) == package[5]
    assert changed.read_bytes() == baseline


@pytest.mark.parametrize("problem,code", [
    ("future_schema", "backup_schema_too_new"), ("future_format", "backup_format_unsupported"),
    ("format", "backup_manifest_invalid"), ("checksum", "backup_checksum_mismatch"),
    ("schema_mismatch", "backup_schema_mismatch"), ("components", "backup_component_mismatch"),
])
def test_manifest_failures_leave_clean_environment_unchanged(package, tmp_path, problem, code):
    def alter(manifest):
        if problem == "future_schema": manifest["schema_version"] = CURRENT_SCHEMA_VERSION + 1
        elif problem == "future_format": manifest["backup_format_version"] = 99
        elif problem == "format": manifest["format_name"] = "random zip"
        elif problem == "checksum": manifest["checksums"]["story.sqlite"] = "0" * 64
        elif problem == "schema_mismatch": manifest["schema_version"] = 4
        elif problem == "components": manifest["included_components"]["drafts"] = False
    changed = rewrite(package, tmp_path, manifest_change=alter)
    root = tmp_path / "must-not-exist"
    with pytest.raises(BackupError) as error:
        StoryBackupService(root).import_backup(changed)
    assert error.value.code == code
    assert not root.exists()


@pytest.mark.parametrize("member", ["manifest.json", "story.sqlite"])
def test_missing_required_member(package, tmp_path, member):
    archive = rewrite(package, tmp_path, omit=member)
    with pytest.raises(BackupError, match="must contain"):
        StoryBackupService(tmp_path / "target").import_backup(archive)


@pytest.mark.parametrize("entry", ["../escape", "/absolute", "C:\\outside", "folder/../../escape", "unexpected.txt"])
def test_zip_path_traversal_and_unexpected_entries_are_rejected(package, tmp_path, entry):
    archive = rewrite(package, tmp_path, extra=(entry, b"unsafe"))
    with pytest.raises(BackupError) as error:
        StoryBackupService(tmp_path / "target").import_backup(archive)
    assert error.value.code == "backup_unsafe_archive"
    assert not (tmp_path / "escape").exists()
    assert not (tmp_path / "target").exists()


def test_symlink_entry_is_rejected(package, tmp_path):
    link = zipfile.ZipInfo("manifest.json")
    link.create_system = 3
    link.external_attr = (stat.S_IFLNK | 0o777) << 16
    archive = rewrite(package, tmp_path, omit="manifest.json", extra=(link, "outside"))
    with pytest.raises(BackupError) as error:
        StoryBackupService(tmp_path / "target").import_backup(archive)
    assert error.value.code == "backup_unsafe_archive"


def test_invalid_canonical_reference_is_rejected(package, tmp_path):
    archive = rewrite(package, tmp_path, db_change=lambda connection:
                      connection.execute("UPDATE relationships SET target_character_id=99999"))
    root = tmp_path / "target"
    with pytest.raises(BackupError):
        StoryBackupService(root).import_backup(archive)
    assert not root.exists()


def test_failed_final_validation_rolls_back_registration_and_files(package, monkeypatch):
    archive, registry, original, story, _, _ = package
    before = registry.registry_path.read_bytes(), story.database.path.read_bytes(), set(registry.stories_directory.iterdir())
    backups = StoryBackupService(registry.root, embedder=RecoveryEmbedder())
    original_validate = backups._validate_story
    calls = 0
    def fail(path, **kwargs):
        nonlocal calls
        calls += 1
        if calls == 2:
            raise BackupError("backup_health_invalid", "simulated failure after file publication")
        return original_validate(path, **kwargs)
    monkeypatch.setattr(backups, "_validate_story", fail)
    with pytest.raises(BackupError):
        backups.import_backup(archive)
    assert before == (registry.registry_path.read_bytes(), story.database.path.read_bytes(), set(registry.stories_directory.iterdir()))
    assert registry.selected_project_id() == original["project_id"]


def test_failed_optional_index_build_is_not_registered(package, monkeypatch):
    archive, registry, _, _, _, _ = package
    before = registry.list_projects(), set(registry.stories_directory.iterdir())
    embedder = RecoveryEmbedder()
    monkeypatch.setattr(embedder, "embed_documents", lambda texts: (_ for _ in ()).throw(RuntimeError("failed model")))
    with pytest.raises(BackupError):
        StoryBackupService(registry.root, embedder=embedder).import_backup(archive, rebuild_index=True)
    assert before == (registry.list_projects(), set(registry.stories_directory.iterdir()))


def test_cli_import_and_export(package, tmp_path, monkeypatch, capsys):
    archive, registry, original, _, _, _ = package
    monkeypatch.setenv("STORY_AGENT_PROJECTS_DIR", str(registry.root))
    monkeypatch.setattr(sys, "argv", ["story-agent", "import-backup", str(archive)])
    assert main.main() == 0
    output = capsys.readouterr().out
    assert "Chapters: 1" in output and "Selection unchanged" in output
    assert registry.selected_project_id() == original["project_id"]
    target = tmp_path / "cli.zip"
    monkeypatch.setattr(sys, "argv", ["story-agent", "backup-create", str(target)])
    assert main.main() == 0
    assert json.loads(capsys.readouterr().out)["action"] == "backup_created"
    assert target.is_file()


def test_export_refuses_existing_output(package):
    archive, registry, _, _, _, _ = package
    before = archive.read_bytes()
    with pytest.raises(FileExistsError):
        StoryBackupService(registry.root).create_backup(archive)
    assert before == archive.read_bytes()


def test_valid_backup_without_drafts_or_history(package, tmp_path):
    def omit_components(connection):
        for table in ("pending_story_changes", "draft_chapters", "canon_commits", "canonical_versions"):
            connection.execute(f"DELETE FROM {table}")
    def manifest_flags(manifest):
        manifest["included_components"].update(drafts=False, version_history=False)
    archive = rewrite(package, tmp_path, manifest_change=manifest_flags, db_change=omit_components)
    result = StoryBackupService(tmp_path / "target").import_backup(archive)
    assert result["drafts_restored"] == result["versions_restored"] == 0
    assert result["chapters_imported"] == 1
    assert result["canon_revision"] == package[4].get_canon_revision()


def test_corrupt_json_manifest_is_rejected(package, tmp_path):
    archive = tmp_path / "invalid-json.zip"
    with zipfile.ZipFile(archive, "w") as output, zipfile.ZipFile(package[0]) as source:
        output.writestr("manifest.json", "not json")
        output.writestr("story.sqlite", source.read("story.sqlite"))
    with pytest.raises(BackupError) as error:
        StoryBackupService(tmp_path / "target").import_backup(archive)
    assert error.value.code == "backup_manifest_invalid"


def test_unrecognized_custom_trigger_is_rejected_before_migration(package, tmp_path):
    archive = rewrite(package, tmp_path, db_change=lambda connection: connection.execute(
        "CREATE TRIGGER untrusted AFTER INSERT ON characters BEGIN DELETE FROM chapters; END"))
    with pytest.raises(BackupError) as error:
        StoryBackupService(tmp_path / "target").import_backup(archive)
    assert error.value.code == "backup_database_unsupported"
    assert not (tmp_path / "target").exists()


def test_duplicate_archive_member_is_rejected(package, tmp_path):
    with pytest.warns(UserWarning, match="Duplicate name"):
        archive = rewrite(package, tmp_path, extra=("manifest.json", "{}"))
    with pytest.raises(BackupError) as error:
        StoryBackupService(tmp_path / "target").import_backup(archive)
    assert error.value.code == "backup_duplicate_entry"


def test_restore_demonstration(package, tmp_path):
    archive, _, _, _, _, _ = package
    root = tmp_path / "fresh-environment"
    receipt = StoryBackupService(root, embedder=RecoveryEmbedder()).import_backup(archive, rebuild_index=True)
    registry = ProjectRegistry(root)
    identifier = receipt["project"]["project_id"]
    health = DiagnosticsService(root, embedder=RecoveryEmbedder()).get_project_health(identifier)
    assert health["overall_status"] == "healthy"
    assert registry.selected_project_id() is None
    registry.select_project(identifier)
    story = StoryService(Database(registry.current_database_path()))
    workspace = StoryWorkspaceService(story)
    assert story.get_character_by_name("Mara").description == "An archivist"
    assert story.get_chapter_by_number(1).title == "Orders"
    assert story.get_timeline_events(1,1)[0].description == "Mara finds the red stone."
    found = RetrievalService(story, RecoveryEmbedder()).search("distrust of authority", source_types=["chapter"])
    assert found["results"][0]["chapter_number"] == 1
    assert workspace.get_current_draft().chapter_number == 2
    assert workspace.get_story_versions()["versions"]
    print(json.dumps({"restored_project": identifier, "story_title": receipt["story_title"],
                     "chapters": receipt["chapters_imported"], "drafts": receipt["drafts_restored"],
                     "versions": receipt["versions_restored"], "health": health["overall_status"],
                     "semantic_index": receipt["semantic_index_status"], "retrieved_chapter": 1,
                     "embedding_provider": "deterministic test vectors", "explicit_selection": True}))
