"""Forward schema migration tests using disposable SQLite databases."""

import hashlib
import sqlite3
from datetime import datetime, timezone

import pytest

from database import CURRENT_SCHEMA_VERSION, Database, DatabaseSchemaError, MIGRATIONS
from services import (
    NewStorySetup,
    ProjectRegistry,
    ProjectRegistryError,
    StoryService,
    StoryWorkspaceService,
)


def _legacy_v1(path):
    """Build the recognized unversioned core schema without later features."""
    connection = sqlite3.connect(path)
    try:
        connection.executescript(
            """
            PRAGMA foreign_keys = ON;
            CREATE TABLE characters (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL, description TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL
            );
            CREATE TABLE character_facts (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                character_id INTEGER NOT NULL, fact TEXT NOT NULL,
                created_at TEXT NOT NULL,
                FOREIGN KEY(character_id) REFERENCES characters(id)
            );
            CREATE TABLE chapters (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                number INTEGER NOT NULL UNIQUE, title TEXT NOT NULL,
                content TEXT NOT NULL, created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );
            CREATE TABLE story_events (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                description TEXT NOT NULL, event_at TEXT NOT NULL,
                chapter_id INTEGER, character_id INTEGER,
                created_at TEXT NOT NULL,
                FOREIGN KEY(chapter_id) REFERENCES chapters(id),
                FOREIGN KEY(character_id) REFERENCES characters(id)
            );
            CREATE TABLE relationships (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                source_character_id INTEGER NOT NULL,
                target_character_id INTEGER NOT NULL,
                relationship_type TEXT NOT NULL,
                description TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
                FOREIGN KEY(source_character_id) REFERENCES characters(id),
                FOREIGN KEY(target_character_id) REFERENCES characters(id)
            );
            CREATE TABLE lore_entries (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                title TEXT NOT NULL, content TEXT NOT NULL,
                created_at TEXT NOT NULL, updated_at TEXT NOT NULL
            );
            CREATE TABLE story_metadata (
                id INTEGER PRIMARY KEY CHECK (id = 1),
                title TEXT NOT NULL, premise TEXT NOT NULL,
                genre TEXT NOT NULL, tone TEXT NOT NULL,
                setting_summary TEXT NOT NULL,
                created_at TEXT NOT NULL, updated_at TEXT NOT NULL
            );
            INSERT INTO story_metadata VALUES
                (1, 'Legacy Harbor', 'An old tale', 'Fantasy', 'Quiet',
                 'A harbor', '2040-01-01T00:00:00+00:00',
                 '2040-01-01T00:00:00+00:00');
            INSERT INTO characters VALUES
                (1, 'Mara', 'A sailor', '2040-01-01T00:00:00+00:00'),
                (2, 'Ivo', 'An archivist', '2040-01-01T00:00:00+00:00');
            INSERT INTO character_facts VALUES
                (1, 1, 'Keeps a star chart', '2040-01-01T00:00:00+00:00');
            INSERT INTO chapters VALUES
                (1, 1, 'Arrival', 'Mara reaches the harbor.',
                 '2040-01-01T00:00:00+00:00', '2040-01-01T00:00:00+00:00');
            INSERT INTO story_events VALUES
                (1, 'Mara arrives', '2040-01-02T00:00:00+00:00', 1, 1,
                 '2040-01-02T00:00:00+00:00');
            INSERT INTO relationships VALUES
                (1, 1, 2, 'allies', 'They share a map',
                 '2040-01-01T00:00:00+00:00', '2040-01-01T00:00:00+00:00');
            INSERT INTO lore_entries VALUES
                (1, 'Moon Tide', 'The sea rises under two moons.',
                 '2040-01-01T00:00:00+00:00', '2040-01-01T00:00:00+00:00');
            """
        )
    finally:
        connection.close()


def _version(path):
    with sqlite3.connect(path) as connection:
        return connection.execute("PRAGMA user_version").fetchone()[0]


def test_new_database_is_current_without_replaying_migrations(tmp_path, monkeypatch):
    called = []
    for source, migration in list(MIGRATIONS.items()):
        def tracked(connection, source=source, migration=migration):
            called.append(source)
            migration(connection)

        monkeypatch.setitem(MIGRATIONS, source, tracked)

    database = Database(tmp_path / "fresh.db")
    database.initialize()
    assert database.schema_status() == {
        "schema_version": CURRENT_SCHEMA_VERSION,
        "current_schema_version": CURRENT_SCHEMA_VERSION,
        "migration_required": False,
        "compatible": True,
    }
    StoryService(database)
    assert called == []
    assert list(tmp_path.glob("*.bak")) == []


def test_legacy_database_migrates_in_order_and_preserves_core_story(tmp_path, monkeypatch):
    path = tmp_path / "legacy.db"
    _legacy_v1(path)
    seen = []
    for source, migration in list(MIGRATIONS.items()):
        def tracked(connection, source=source, migration=migration):
            seen.append(source)
            migration(connection)

        monkeypatch.setitem(MIGRATIONS, source, tracked)

    database = Database(path)
    assert database.schema_status()["schema_version"] == 0
    assert database.schema_status()["migration_required"] is True
    story = StoryService(database)

    assert seen == list(range(1, CURRENT_SCHEMA_VERSION))
    assert _version(path) == CURRENT_SCHEMA_VERSION
    assert StoryWorkspaceService(story).get_metadata().title == "Legacy Harbor"
    mara = story.get_character_by_name("Mara")
    ivo = story.get_character_by_name("Ivo")
    assert story.list_character_facts(mara.id)[0].fact == "Keeps a star chart"
    assert story.get_relationship(mara.id, ivo.id).relationship_type == "allies"
    assert story.get_chapter_by_number(1).content == "Mara reaches the harbor."
    assert story.get_timeline_events()[0].description == "Mara arrives"
    assert story.search_lore("two moons")[0].title == "Moon Tide"
    assert list(tmp_path.glob("legacy.db.schema-v0.*.bak"))

    # A restart does not replay migrations or make another backup.
    backup_count = len(list(tmp_path.glob("*.bak")))
    StoryService(Database(path))
    assert seen == list(range(1, CURRENT_SCHEMA_VERSION))
    assert len(list(tmp_path.glob("*.bak"))) == backup_count


def test_explicit_v1_database_runs_each_forward_step(tmp_path, monkeypatch):
    path = tmp_path / "v1-story.db"
    _legacy_v1(path)
    with sqlite3.connect(path) as connection:
        connection.execute("PRAGMA user_version = 1")

    seen = []
    for source, migration in list(MIGRATIONS.items()):
        def tracked(connection, source=source, migration=migration):
            seen.append(source)
            migration(connection)

        monkeypatch.setitem(MIGRATIONS, source, tracked)

    story = StoryService(Database(path))
    assert seen == list(range(1, CURRENT_SCHEMA_VERSION))
    assert _version(path) == CURRENT_SCHEMA_VERSION
    assert story.get_chapter_by_number(1).content == "Mara reaches the harbor."
    assert list(tmp_path.glob("v1-story.db.schema-v1.*.bak"))


def test_migration_failure_rolls_back_version_and_data(tmp_path, monkeypatch):
    path = tmp_path / "broken-migration.db"
    _legacy_v1(path)
    before = hashlib.sha256(path.read_bytes()).hexdigest()

    def fail_after_write(connection):
        connection.execute("CREATE TABLE incomplete_migration (id INTEGER)")
        raise RuntimeError("simulated migration failure")

    monkeypatch.setitem(MIGRATIONS, 2, fail_after_write)
    with pytest.raises(DatabaseSchemaError) as failure:
        Database(path).initialize()

    assert failure.value.code == "migration_failed"
    assert _version(path) == 0
    assert hashlib.sha256(path.read_bytes()).hexdigest() == before
    with sqlite3.connect(path) as connection:
        assert connection.execute(
            "SELECT name FROM sqlite_master WHERE name = 'incomplete_migration'"
        ).fetchone() is None
        assert connection.execute("SELECT name FROM characters WHERE id = 1").fetchone()[0] == "Mara"
    assert list(tmp_path.glob("broken-migration.db.schema-v0.*.bak"))


def test_newer_and_unrecognized_databases_are_not_modified(tmp_path):
    newer = tmp_path / "newer.db"
    Database(newer).initialize()
    with sqlite3.connect(newer) as connection:
        connection.execute(f"PRAGMA user_version = {CURRENT_SCHEMA_VERSION + 1}")
    before = hashlib.sha256(newer.read_bytes()).hexdigest()

    with pytest.raises(DatabaseSchemaError) as error:
        StoryService(Database(newer))
    assert error.value.code == "schema_too_new"
    assert Database(newer).schema_status()["compatible"] is False
    assert hashlib.sha256(newer.read_bytes()).hexdigest() == before

    unrelated = tmp_path / "unrelated.db"
    with sqlite3.connect(unrelated) as connection:
        connection.execute("CREATE TABLE unrelated (text TEXT)")
    before = hashlib.sha256(unrelated.read_bytes()).hexdigest()
    with pytest.raises(DatabaseSchemaError) as error:
        Database(unrelated).initialize()
    assert error.value.code == "unrecognized_database"
    assert hashlib.sha256(unrelated.read_bytes()).hexdigest() == before


def test_project_listing_is_read_only_and_selection_migrates_only_target(tmp_path):
    registry = ProjectRegistry(tmp_path / "projects")
    first = registry.create_project("Older")
    first_path = registry.current_database_path()
    second = registry.create_project("Current")
    second_path = registry.current_database_path()

    # Represent an older, already registered project without changing its data.
    with sqlite3.connect(first_path) as connection:
        connection.execute("DROP INDEX idx_canon_commits_chapter_active")
        connection.execute("PRAGMA user_version = 3")
    listing = {item["display_name"]: item for item in registry.list_projects()["projects"]}
    assert listing["Older"]["schema_version"] == 3
    assert listing["Older"]["migration_required"] is True
    assert _version(first_path) == 3
    assert _version(second_path) == CURRENT_SCHEMA_VERSION

    registry.select_project(first["project_id"])
    assert _version(first_path) == CURRENT_SCHEMA_VERSION
    assert _version(second_path) == CURRENT_SCHEMA_VERSION
    assert registry.current_project()["project"]["project_id"] == first["project_id"]
    assert second["project_id"] != first["project_id"]


def test_newer_project_refuses_selection_and_preserves_current_project(tmp_path):
    registry = ProjectRegistry(tmp_path / "projects")
    newer = registry.create_project("Newer")
    newer_path = registry.current_database_path()
    current = registry.create_project("Current")
    with sqlite3.connect(newer_path) as connection:
        connection.execute(f"PRAGMA user_version = {CURRENT_SCHEMA_VERSION + 1}")
    before = hashlib.sha256(newer_path.read_bytes()).hexdigest()

    with pytest.raises(ProjectRegistryError) as error:
        registry.select_project(newer["project_id"])
    assert error.value.code == "schema_too_new"
    assert registry.current_project()["project"]["project_id"] == current["project_id"]
    assert hashlib.sha256(newer_path.read_bytes()).hexdigest() == before


def test_v3_migration_preserves_drafts_versions_receipts_and_undo(tmp_path):
    path = tmp_path / "rich-story.db"
    story = StoryService(Database(path))
    workspace = StoryWorkspaceService(story)
    workspace.initialize_story(NewStorySetup(
        title="Harbor", premise="A journey", genre="Fantasy", tone="Quiet",
        setting_summary="A coast", main_character_name="Mara",
    ))
    mara = story.get_character_by_name("Mara")
    ivo = story.create_character("Ivo", "An archivist")
    story.add_character_fact(mara.id, "Keeps a map")
    story.save_relationship(mara.id, ivo.id, "allies", "They share a route")
    story.create_lore("Moon Tide", "The tide rises at night")
    workspace.append_to_draft(1, "Arrival", "Mara arrives.", "Mara arrives at port")
    workspace.mark_draft_ready()
    receipt = workspace.commit_current_draft([], [], continuity_reviewed=True)
    story.add_story_event(
        "Mara reaches the harbor", datetime(2040, 1, 1, tzinfo=timezone.utc),
        receipt["chapter"]["id"], mara.id,
    )
    workspace.append_to_draft(2, "Departure", "Mara sails onward.")
    before_revision = workspace.get_canon_revision()

    with sqlite3.connect(path) as connection:
        connection.execute("DROP INDEX idx_canon_commits_chapter_active")
        connection.execute("PRAGMA user_version = 3")
    reopened = StoryService(Database(path))
    reopened_workspace = StoryWorkspaceService(reopened)

    assert _version(path) == CURRENT_SCHEMA_VERSION
    assert reopened_workspace.get_metadata().title == "Harbor"
    assert reopened.get_character_by_name("Mara") is not None
    assert reopened.list_character_facts(mara.id)[0].fact == "Keeps a map"
    assert reopened.get_relationship(mara.id, ivo.id).relationship_type == "allies"
    assert reopened.get_chapter_by_number(1).summary == "Mara arrives at port"
    assert reopened.get_timeline_events()[0].description == "Mara reaches the harbor"
    assert reopened.search_lore("tide")
    assert reopened_workspace.get_current_draft().content == "Mara sails onward."
    assert reopened_workspace.get_story_versions()["versions"][0]["version_id"] == receipt["canonical_version_id"]
    assert reopened_workspace.get_recent_canon_changes()["changes"][0]["commit_id"] == receipt["commit_id"]
    assert reopened_workspace.get_canon_revision() == before_revision

    reopened_workspace.undo_last_commit(receipt["canonical_version_id"])
    assert _version(path) == CURRENT_SCHEMA_VERSION
    assert reopened_workspace.get_recent_canon_changes()["changes"] == []
