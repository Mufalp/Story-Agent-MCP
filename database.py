import sqlite3
import uuid
from pathlib import Path
from collections.abc import Callable


# Version 0 is reserved for databases created before explicit schema versions.
# Such databases are recognized against the original story table contract before
# they can enter the ordered migration chain.
CURRENT_SCHEMA_VERSION = 5
LEGACY_BASELINE_VERSION = 1


class DatabaseSchemaError(RuntimeError):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


SCHEMA = """
CREATE TABLE IF NOT EXISTS characters (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    description TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS character_facts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    character_id INTEGER NOT NULL,
    fact TEXT NOT NULL,
    created_at TEXT NOT NULL,
    FOREIGN KEY (character_id) REFERENCES characters(id) ON DELETE RESTRICT
);

CREATE TABLE IF NOT EXISTS chapters (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    number INTEGER NOT NULL UNIQUE CHECK (number > 0),
    title TEXT NOT NULL,
    content TEXT NOT NULL,
    summary TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS story_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    description TEXT NOT NULL,
    event_at TEXT NOT NULL,
    chapter_id INTEGER,
    character_id INTEGER,
    created_at TEXT NOT NULL,
    FOREIGN KEY (chapter_id) REFERENCES chapters(id) ON DELETE RESTRICT,
    FOREIGN KEY (character_id) REFERENCES characters(id) ON DELETE RESTRICT
);

CREATE TABLE IF NOT EXISTS relationships (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    source_character_id INTEGER NOT NULL,
    target_character_id INTEGER NOT NULL,
    relationship_type TEXT NOT NULL,
    description TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    CHECK (source_character_id <> target_character_id),
    UNIQUE (source_character_id, target_character_id),
    FOREIGN KEY (source_character_id) REFERENCES characters(id) ON DELETE RESTRICT,
    FOREIGN KEY (target_character_id) REFERENCES characters(id) ON DELETE RESTRICT
);

CREATE TABLE IF NOT EXISTS lore_entries (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    title TEXT NOT NULL,
    content TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS story_metadata (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    title TEXT NOT NULL,
    premise TEXT NOT NULL,
    genre TEXT NOT NULL,
    tone TEXT NOT NULL,
    setting_summary TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS draft_chapters (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    chapter_number INTEGER NOT NULL CHECK (chapter_number > 0),
    title TEXT NOT NULL,
    content TEXT NOT NULL DEFAULT '',
    summary_so_far TEXT NOT NULL DEFAULT '',
    revision INTEGER NOT NULL DEFAULT 1 CHECK (revision > 0),
    status TEXT NOT NULL CHECK (
        status IN ('in_progress', 'ready_for_commit', 'committed', 'discarded')
    ),
    canonical_chapter_id INTEGER,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    committed_at TEXT,
    UNIQUE (chapter_number),
    FOREIGN KEY (canonical_chapter_id) REFERENCES chapters(id) ON DELETE RESTRICT
);

CREATE UNIQUE INDEX IF NOT EXISTS idx_draft_chapters_one_active
    ON draft_chapters((1))
    WHERE status IN ('in_progress', 'ready_for_commit');

CREATE TABLE IF NOT EXISTS pending_story_changes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    draft_id INTEGER NOT NULL,
    change_type TEXT NOT NULL CHECK (
        change_type IN (
            'event', 'character_fact', 'relationship', 'lore', 'new_character'
        )
    ),
    payload_json TEXT NOT NULL,
    evidence TEXT NOT NULL,
    change_hash TEXT NOT NULL,
    status TEXT NOT NULL CHECK (
        status IN ('pending', 'accepted', 'rejected')
    ),
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    UNIQUE (draft_id, change_hash),
    FOREIGN KEY (draft_id) REFERENCES draft_chapters(id) ON DELETE RESTRICT
);

CREATE INDEX IF NOT EXISTS idx_pending_story_changes_draft
    ON pending_story_changes(draft_id, status, id);

-- A canonical version contains the complete deterministic canon immediately
-- before one chapter commit. Draft state and derived search data are excluded.
CREATE TABLE IF NOT EXISTS canonical_versions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    operation TEXT NOT NULL CHECK (operation = 'chapter_commit'),
    chapter_number INTEGER NOT NULL CHECK (chapter_number > 0),
    snapshot_json TEXT NOT NULL,
    created_at TEXT NOT NULL,
    restored_at TEXT
);

CREATE INDEX IF NOT EXISTS idx_canonical_versions_restore_order
    ON canonical_versions(restored_at, id DESC);

-- User-facing canonical revision. Unlike the semantic-index staleness counter,
-- this advances once per successful canonical domain transaction.
CREATE TABLE IF NOT EXISTS canon_state (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    revision INTEGER NOT NULL CHECK (revision >= 0)
);
INSERT OR IGNORE INTO canon_state (id, revision) VALUES (1, 0);

-- Workflow transactions suppress row-level revision triggers, apply all
-- related writes, then advance canon_state exactly once before commit.
CREATE TABLE IF NOT EXISTS canon_revision_control (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    suppressed INTEGER NOT NULL CHECK (suppressed IN (0, 1))
);
INSERT OR IGNORE INTO canon_revision_control (id, suppressed) VALUES (1, 0);

CREATE TABLE IF NOT EXISTS canon_commits (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    version_id INTEGER NOT NULL UNIQUE,
    canon_revision INTEGER NOT NULL UNIQUE CHECK (canon_revision > 0),
    story_title TEXT,
    chapter_number INTEGER NOT NULL CHECK (chapter_number > 0),
    chapter_summary TEXT NOT NULL,
    delta_json TEXT NOT NULL,
    created_at TEXT NOT NULL,
    active INTEGER NOT NULL DEFAULT 1 CHECK (active IN (0, 1)),
    undone_at TEXT,
    undone_by_revision INTEGER,
    FOREIGN KEY (version_id) REFERENCES canonical_versions(id) ON DELETE RESTRICT
);

CREATE INDEX IF NOT EXISTS idx_canon_commits_recent_active
    ON canon_commits(active, canon_revision DESC);

CREATE INDEX IF NOT EXISTS idx_character_facts_character
    ON character_facts(character_id, id);
CREATE INDEX IF NOT EXISTS idx_story_events_timeline
    ON story_events(event_at, id);
CREATE INDEX IF NOT EXISTS idx_story_events_chapter
    ON story_events(chapter_id);
CREATE INDEX IF NOT EXISTS idx_story_events_character
    ON story_events(character_id);

CREATE TRIGGER IF NOT EXISTS canon_revision_metadata_insert
AFTER INSERT ON story_metadata
WHEN (SELECT suppressed FROM canon_revision_control WHERE id = 1) = 0
BEGIN UPDATE canon_state SET revision = revision + 1 WHERE id = 1; END;
CREATE TRIGGER IF NOT EXISTS canon_revision_metadata_update
AFTER UPDATE ON story_metadata
WHEN (SELECT suppressed FROM canon_revision_control WHERE id = 1) = 0
BEGIN UPDATE canon_state SET revision = revision + 1 WHERE id = 1; END;

CREATE TRIGGER IF NOT EXISTS canon_revision_characters_insert
AFTER INSERT ON characters
WHEN (SELECT suppressed FROM canon_revision_control WHERE id = 1) = 0
BEGIN UPDATE canon_state SET revision = revision + 1 WHERE id = 1; END;
CREATE TRIGGER IF NOT EXISTS canon_revision_characters_update
AFTER UPDATE ON characters
WHEN (SELECT suppressed FROM canon_revision_control WHERE id = 1) = 0
BEGIN UPDATE canon_state SET revision = revision + 1 WHERE id = 1; END;
CREATE TRIGGER IF NOT EXISTS canon_revision_characters_delete
AFTER DELETE ON characters
WHEN (SELECT suppressed FROM canon_revision_control WHERE id = 1) = 0
BEGIN UPDATE canon_state SET revision = revision + 1 WHERE id = 1; END;

CREATE TRIGGER IF NOT EXISTS canon_revision_facts_insert
AFTER INSERT ON character_facts
WHEN (SELECT suppressed FROM canon_revision_control WHERE id = 1) = 0
BEGIN UPDATE canon_state SET revision = revision + 1 WHERE id = 1; END;
CREATE TRIGGER IF NOT EXISTS canon_revision_facts_update
AFTER UPDATE ON character_facts
WHEN (SELECT suppressed FROM canon_revision_control WHERE id = 1) = 0
BEGIN UPDATE canon_state SET revision = revision + 1 WHERE id = 1; END;
CREATE TRIGGER IF NOT EXISTS canon_revision_facts_delete
AFTER DELETE ON character_facts
WHEN (SELECT suppressed FROM canon_revision_control WHERE id = 1) = 0
BEGIN UPDATE canon_state SET revision = revision + 1 WHERE id = 1; END;

CREATE TRIGGER IF NOT EXISTS canon_revision_chapters_insert
AFTER INSERT ON chapters
WHEN (SELECT suppressed FROM canon_revision_control WHERE id = 1) = 0
BEGIN UPDATE canon_state SET revision = revision + 1 WHERE id = 1; END;
CREATE TRIGGER IF NOT EXISTS canon_revision_chapters_update
AFTER UPDATE ON chapters
WHEN (SELECT suppressed FROM canon_revision_control WHERE id = 1) = 0
BEGIN UPDATE canon_state SET revision = revision + 1 WHERE id = 1; END;
CREATE TRIGGER IF NOT EXISTS canon_revision_chapters_delete
AFTER DELETE ON chapters
WHEN (SELECT suppressed FROM canon_revision_control WHERE id = 1) = 0
BEGIN UPDATE canon_state SET revision = revision + 1 WHERE id = 1; END;

CREATE TRIGGER IF NOT EXISTS canon_revision_events_insert
AFTER INSERT ON story_events
WHEN (SELECT suppressed FROM canon_revision_control WHERE id = 1) = 0
BEGIN UPDATE canon_state SET revision = revision + 1 WHERE id = 1; END;
CREATE TRIGGER IF NOT EXISTS canon_revision_events_update
AFTER UPDATE ON story_events
WHEN (SELECT suppressed FROM canon_revision_control WHERE id = 1) = 0
BEGIN UPDATE canon_state SET revision = revision + 1 WHERE id = 1; END;
CREATE TRIGGER IF NOT EXISTS canon_revision_events_delete
AFTER DELETE ON story_events
WHEN (SELECT suppressed FROM canon_revision_control WHERE id = 1) = 0
BEGIN UPDATE canon_state SET revision = revision + 1 WHERE id = 1; END;

CREATE TRIGGER IF NOT EXISTS canon_revision_relationships_insert
AFTER INSERT ON relationships
WHEN (SELECT suppressed FROM canon_revision_control WHERE id = 1) = 0
BEGIN UPDATE canon_state SET revision = revision + 1 WHERE id = 1; END;
CREATE TRIGGER IF NOT EXISTS canon_revision_relationships_update
AFTER UPDATE ON relationships
WHEN (SELECT suppressed FROM canon_revision_control WHERE id = 1) = 0
BEGIN UPDATE canon_state SET revision = revision + 1 WHERE id = 1; END;
CREATE TRIGGER IF NOT EXISTS canon_revision_relationships_delete
AFTER DELETE ON relationships
WHEN (SELECT suppressed FROM canon_revision_control WHERE id = 1) = 0
BEGIN UPDATE canon_state SET revision = revision + 1 WHERE id = 1; END;

CREATE TRIGGER IF NOT EXISTS canon_revision_lore_insert
AFTER INSERT ON lore_entries
WHEN (SELECT suppressed FROM canon_revision_control WHERE id = 1) = 0
BEGIN UPDATE canon_state SET revision = revision + 1 WHERE id = 1; END;
CREATE TRIGGER IF NOT EXISTS canon_revision_lore_update
AFTER UPDATE ON lore_entries
WHEN (SELECT suppressed FROM canon_revision_control WHERE id = 1) = 0
BEGIN UPDATE canon_state SET revision = revision + 1 WHERE id = 1; END;
CREATE TRIGGER IF NOT EXISTS canon_revision_lore_delete
AFTER DELETE ON lore_entries
WHEN (SELECT suppressed FROM canon_revision_control WHERE id = 1) = 0
BEGIN UPDATE canon_state SET revision = revision + 1 WHERE id = 1; END;

-- Semantic search data is derived and may always be rebuilt from canonical
-- tables. A revision counter lets read paths reject stale results cheaply.
CREATE TABLE IF NOT EXISTS search_canonical_revision (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    revision INTEGER NOT NULL
);
INSERT OR IGNORE INTO search_canonical_revision (id, revision) VALUES (1, 0);

CREATE TABLE IF NOT EXISTS semantic_index_state (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    model_name TEXT NOT NULL,
    dimension INTEGER NOT NULL CHECK (dimension > 0),
    canonical_revision INTEGER NOT NULL,
    chunk_count INTEGER NOT NULL CHECK (chunk_count >= 0),
    rebuilt_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS semantic_chunks (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    source_type TEXT NOT NULL CHECK (
        source_type IN ('chapter', 'lore', 'event', 'character_fact')
    ),
    source_id INTEGER NOT NULL,
    chunk_kind TEXT NOT NULL,
    chunk_index INTEGER NOT NULL CHECK (chunk_index >= 0),
    chapter_number INTEGER,
    title TEXT,
    character_name TEXT,
    text TEXT NOT NULL,
    content_hash TEXT NOT NULL,
    model_name TEXT NOT NULL,
    dimension INTEGER NOT NULL CHECK (dimension > 0),
    embedding BLOB NOT NULL,
    UNIQUE (source_type, source_id, chunk_kind, chunk_index, model_name)
);

CREATE INDEX IF NOT EXISTS idx_semantic_chunks_source
    ON semantic_chunks(source_type, source_id);

CREATE TRIGGER IF NOT EXISTS search_revision_chapters_insert
AFTER INSERT ON chapters BEGIN
    UPDATE search_canonical_revision SET revision = revision + 1 WHERE id = 1;
END;
CREATE TRIGGER IF NOT EXISTS search_revision_chapters_update
AFTER UPDATE ON chapters BEGIN
    UPDATE search_canonical_revision SET revision = revision + 1 WHERE id = 1;
END;
CREATE TRIGGER IF NOT EXISTS search_revision_chapters_delete
AFTER DELETE ON chapters BEGIN
    UPDATE search_canonical_revision SET revision = revision + 1 WHERE id = 1;
END;

CREATE TRIGGER IF NOT EXISTS search_revision_lore_insert
AFTER INSERT ON lore_entries BEGIN
    UPDATE search_canonical_revision SET revision = revision + 1 WHERE id = 1;
END;
CREATE TRIGGER IF NOT EXISTS search_revision_lore_update
AFTER UPDATE ON lore_entries BEGIN
    UPDATE search_canonical_revision SET revision = revision + 1 WHERE id = 1;
END;
CREATE TRIGGER IF NOT EXISTS search_revision_lore_delete
AFTER DELETE ON lore_entries BEGIN
    UPDATE search_canonical_revision SET revision = revision + 1 WHERE id = 1;
END;

CREATE TRIGGER IF NOT EXISTS search_revision_events_insert
AFTER INSERT ON story_events BEGIN
    UPDATE search_canonical_revision SET revision = revision + 1 WHERE id = 1;
END;
CREATE TRIGGER IF NOT EXISTS search_revision_events_update
AFTER UPDATE ON story_events BEGIN
    UPDATE search_canonical_revision SET revision = revision + 1 WHERE id = 1;
END;
CREATE TRIGGER IF NOT EXISTS search_revision_events_delete
AFTER DELETE ON story_events BEGIN
    UPDATE search_canonical_revision SET revision = revision + 1 WHERE id = 1;
END;

CREATE TRIGGER IF NOT EXISTS search_revision_facts_insert
AFTER INSERT ON character_facts BEGIN
    UPDATE search_canonical_revision SET revision = revision + 1 WHERE id = 1;
END;
CREATE TRIGGER IF NOT EXISTS search_revision_facts_update
AFTER UPDATE ON character_facts BEGIN
    UPDATE search_canonical_revision SET revision = revision + 1 WHERE id = 1;
END;
CREATE TRIGGER IF NOT EXISTS search_revision_facts_delete
AFTER DELETE ON character_facts BEGIN
    UPDATE search_canonical_revision SET revision = revision + 1 WHERE id = 1;
END;
"""


V3_SCHEMA = SCHEMA
# Version 4 supports chapter-scoped commit diagnostics.
V4_INDEX_SQL = """CREATE INDEX IF NOT EXISTS idx_canon_commits_chapter_active
    ON canon_commits(chapter_number, active, canon_revision DESC);"""
INDEX_MANIFEST_SCHEMA = """
CREATE TABLE IF NOT EXISTS semantic_index_manifest (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    project_id TEXT NOT NULL,
    index_version INTEGER NOT NULL,
    schema_version INTEGER NOT NULL,
    chunking_version INTEGER NOT NULL,
    source_count INTEGER NOT NULL,
    canon_revision INTEGER NOT NULL,
    source_digest TEXT NOT NULL,
    vector_digest TEXT NOT NULL,
    build_complete INTEGER NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
"""
SCHEMA = V3_SCHEMA + "\n" + V4_INDEX_SQL + "\n" + INDEX_MANIFEST_SCHEMA
UNDIRECTED_RELATIONSHIP_INDEX_SQL = """CREATE UNIQUE INDEX IF NOT EXISTS
    idx_relationships_undirected_pair
    ON relationships(
        min(source_character_id, target_character_id),
        max(source_character_id, target_character_id)
    )"""

# This is a fixed excerpt of the version 3 schema, used only for the first
# ordered step. Version detection never depends on these table names.
DRAFT_SCHEMA = V3_SCHEMA[
    V3_SCHEMA.index("CREATE TABLE IF NOT EXISTS draft_chapters") :
    V3_SCHEMA.index("-- A canonical version contains")
]

LEGACY_REQUIRED_COLUMNS: dict[str, frozenset[str]] = {
    "characters": frozenset({"id", "name", "description", "created_at"}),
    "character_facts": frozenset({"id", "character_id", "fact", "created_at"}),
    "chapters": frozenset({"id", "number", "title", "content", "created_at", "updated_at"}),
    "story_events": frozenset({"id", "description", "event_at", "chapter_id", "character_id", "created_at"}),
    "relationships": frozenset({"id", "source_character_id", "target_character_id", "relationship_type", "description", "created_at", "updated_at"}),
    "lore_entries": frozenset({"id", "title", "content", "created_at", "updated_at"}),
}

V2_REQUIRED_COLUMNS: dict[str, frozenset[str]] = {
    "chapters": frozenset({"summary"}),
    "draft_chapters": frozenset({
        "id", "chapter_number", "title", "content", "summary_so_far",
        "revision", "status", "canonical_chapter_id", "created_at",
        "updated_at", "committed_at",
    }),
    "pending_story_changes": frozenset({
        "id", "draft_id", "change_type", "payload_json", "evidence",
        "change_hash", "status", "created_at", "updated_at",
    }),
}

V3_REQUIRED_COLUMNS: dict[str, frozenset[str]] = {
    "story_metadata": frozenset({
        "id", "title", "premise", "genre", "tone", "setting_summary",
        "created_at", "updated_at",
    }),
    "canonical_versions": frozenset({
        "id", "operation", "chapter_number", "snapshot_json", "created_at",
        "restored_at",
    }),
    "canon_state": frozenset({"id", "revision"}),
    "canon_revision_control": frozenset({"id", "suppressed"}),
    "canon_commits": frozenset({
        "id", "version_id", "canon_revision", "story_title",
        "chapter_number", "chapter_summary", "delta_json", "created_at",
        "active", "undone_at", "undone_by_revision",
    }),
    "search_canonical_revision": frozenset({"id", "revision"}),
    "semantic_index_state": frozenset({
        "id", "model_name", "dimension", "canonical_revision",
        "chunk_count", "rebuilt_at",
    }),
    "semantic_chunks": frozenset({
        "id", "source_type", "source_id", "chunk_kind", "chunk_index",
        "chapter_number", "title", "character_name", "text", "content_hash",
        "model_name", "dimension", "embedding",
    }),
}


def _execute_sql_statements(connection: sqlite3.Connection, sql: str) -> None:
    """Execute our fixed schema statements without executescript's implicit commit."""
    statement = ""
    for line in sql.splitlines(keepends=True):
        statement += line
        if sqlite3.complete_statement(statement):
            connection.execute(statement)
            statement = ""
    if statement.strip():
        raise DatabaseSchemaError("migration_failed", "An internal schema statement is incomplete.")


class Database:
    """Owns SQLite setup while keeping SQL concerns out of domain models."""

    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)

    def initialize(self) -> None:
        if not self.path.exists():
            self.path.parent.mkdir(parents=True, exist_ok=True)
        connection = self._raw_connect()
        try:
            version = self._version(connection)
            if version > CURRENT_SCHEMA_VERSION:
                raise DatabaseSchemaError(
                    "schema_too_new",
                    "This story was created with a newer version of story-agent.",
                )
            tables = self._table_names(connection)
            if version == CURRENT_SCHEMA_VERSION:
                self._validate_schema(connection, version)
                self._validate_integrity(connection)
                return
            if version == 0 and not tables:
                self._create_current(connection)
                return
            if version == 0:
                self._validate_legacy(connection)
            else:
                self._validate_schema(connection, version)

            self._validate_integrity(connection)

            # The backup is made before any migration write. An unsuccessful
            # migration leaves it available and rolls the original DB back.
            self._backup(connection, version)
            try:
                connection.execute("BEGIN IMMEDIATE")
                if version == 0:
                    connection.execute(f"PRAGMA user_version = {LEGACY_BASELINE_VERSION}")
                    version = LEGACY_BASELINE_VERSION
                while version < CURRENT_SCHEMA_VERSION:
                    migration = MIGRATIONS.get(version)
                    if migration is None:
                        raise DatabaseSchemaError(
                            "migration_unavailable",
                            f"No migration is available from schema version {version}.",
                        )
                    migration(connection)
                    target = version + 1
                    self._validate_schema(connection, target)
                    connection.execute(f"PRAGMA user_version = {target}")
                    version = target
                self._create_undirected_relationship_index(connection)
                self._validate_integrity(connection)
                connection.commit()
            except Exception as exc:
                connection.rollback()
                if isinstance(exc, DatabaseSchemaError):
                    raise
                raise DatabaseSchemaError(
                    "migration_failed",
                    f"Story schema migration failed; the original database was left unchanged: {exc}",
                ) from exc
        finally:
            connection.close()

    def schema_status(self) -> dict[str, object]:
        """Read a database's version without opening it for writes or migrating."""
        if not self.path.is_file():
            raise DatabaseSchemaError("database_missing", "The story database does not exist.")
        uri = f"{self.path.resolve().as_uri()}?mode=ro"
        connection = sqlite3.connect(uri, uri=True)
        connection.row_factory = sqlite3.Row
        try:
            version = self._version(connection)
            if version == 0:
                self._validate_legacy(connection)
            elif version <= CURRENT_SCHEMA_VERSION:
                self._validate_schema(connection, version)
            return {
                "schema_version": version,
                "current_schema_version": CURRENT_SCHEMA_VERSION,
                "migration_required": version < CURRENT_SCHEMA_VERSION,
                "compatible": version <= CURRENT_SCHEMA_VERSION,
            }
        finally:
            connection.close()

    def connect(self) -> sqlite3.Connection:
        if not self.path.is_file():
            raise DatabaseSchemaError("database_missing", "The story database does not exist.")
        connection = self._raw_connect()
        version = self._version(connection)
        if version != CURRENT_SCHEMA_VERSION:
            connection.close()
            if version > CURRENT_SCHEMA_VERSION:
                raise DatabaseSchemaError(
                    "schema_too_new",
                    "This story was created with a newer version of story-agent.",
                )
            raise DatabaseSchemaError(
                "migration_required",
                "This story database must be migrated before it can be used.",
            )
        return connection

    def _raw_connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.path)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        return connection

    @staticmethod
    def _version(connection: sqlite3.Connection) -> int:
        return int(connection.execute("PRAGMA user_version").fetchone()[0])

    @staticmethod
    def _table_names(connection: sqlite3.Connection) -> set[str]:
        return {
            str(row[0])
            for row in connection.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table' "
                "AND name NOT LIKE 'sqlite_%'"
            )
        }

    @staticmethod
    def _columns(connection: sqlite3.Connection, table: str) -> set[str]:
        # Table names come only from fixed application constants.
        return {str(row["name"]) for row in connection.execute(f"PRAGMA table_info({table})")}

    @classmethod
    def _validate_legacy(cls, connection: sqlite3.Connection) -> None:
        tables = cls._table_names(connection)
        if not set(LEGACY_REQUIRED_COLUMNS).issubset(tables):
            raise DatabaseSchemaError(
                "unrecognized_database",
                "This SQLite file is not a recognized story-agent database.",
            )
        for table, required in LEGACY_REQUIRED_COLUMNS.items():
            if not required.issubset(cls._columns(connection, table)):
                raise DatabaseSchemaError(
                    "unrecognized_database",
                    "This SQLite file is not a recognized story-agent database.",
                )

    @classmethod
    def _validate_schema(cls, connection: sqlite3.Connection, version: int) -> None:
        cls._validate_legacy(connection)
        if version >= 2:
            cls._require_columns(connection, V2_REQUIRED_COLUMNS, version)
        if version >= 3:
            # Search tables are disposable cache structures, not canon prerequisites.
            cls._require_columns(connection, {
                table: columns for table, columns in V3_REQUIRED_COLUMNS.items()
                if table not in {"semantic_chunks", "semantic_index_state"}
            }, version)
        if version >= 4:
            row = connection.execute(
                "SELECT 1 FROM sqlite_master WHERE type = 'index' "
                "AND name = 'idx_canon_commits_chapter_active'"
            ).fetchone()
            if row is None:
                raise DatabaseSchemaError("schema_invalid", "Current schema index is missing.")

    @classmethod
    def _require_columns(
        cls,
        connection: sqlite3.Connection,
        required_tables: dict[str, frozenset[str]],
        version: int,
    ) -> None:
        tables = cls._table_names(connection)
        for table, required in required_tables.items():
            if table not in tables or not required.issubset(cls._columns(connection, table)):
                raise DatabaseSchemaError(
                    "schema_invalid", f"Schema version {version} has an incompatible {table} table."
                )

    @classmethod
    def _validate_integrity(cls, connection: sqlite3.Connection) -> None:
        if connection.execute("PRAGMA quick_check").fetchone()[0] != "ok":
            raise DatabaseSchemaError("schema_invalid", "Story database integrity check failed.")
        if connection.execute("PRAGMA foreign_key_check").fetchone() is not None:
            raise DatabaseSchemaError("schema_invalid", "Story database has invalid references.")
        fields = ("title", "premise", "genre", "tone", "setting_summary")
        if "story_metadata" in cls._table_names(connection) and set(fields).issubset(cls._columns(connection, "story_metadata")):
            row = connection.execute("SELECT * FROM story_metadata WHERE id=1").fetchone()
            if row is not None and any(not isinstance(row[field], str) or not row[field].strip() for field in fields):
                raise DatabaseSchemaError("schema_invalid", "Story metadata has missing required values.")

    @classmethod
    def _create_current(cls, connection: sqlite3.Connection) -> None:
        try:
            connection.execute("BEGIN IMMEDIATE")
            _execute_sql_statements(connection, SCHEMA)
            cls._create_undirected_relationship_index(connection)
            connection.execute(f"PRAGMA user_version = {CURRENT_SCHEMA_VERSION}")
            cls._validate_schema(connection, CURRENT_SCHEMA_VERSION)
            connection.commit()
        except Exception:
            connection.rollback()
            raise

    def _backup(self, connection: sqlite3.Connection, version: int) -> None:
        name = f"{self.path.name}.schema-v{version}.{uuid.uuid4().hex}.bak"
        backup_path = self.path.with_name(name)
        destination = sqlite3.connect(backup_path)
        try:
            connection.backup(destination)
        finally:
            destination.close()

    @staticmethod
    def _create_undirected_relationship_index(connection: sqlite3.Connection) -> None:
        try:
            connection.execute(UNDIRECTED_RELATIONSHIP_INDEX_SQL)
        except sqlite3.IntegrityError:
            # A legacy story may already have both directions. Preserve it;
            # domain writes report that conflict instead of rewriting history.
            pass


def _migrate_v1_to_v2(connection: sqlite3.Connection) -> None:
    """Add chapter summaries and persistent draft storage to the core schema."""
    if "summary" not in Database._columns(connection, "chapters"):
        connection.execute("ALTER TABLE chapters ADD COLUMN summary TEXT NOT NULL DEFAULT ''")
    _execute_sql_statements(connection, DRAFT_SCHEMA)
    if "revision" not in Database._columns(connection, "draft_chapters"):
        connection.execute("ALTER TABLE draft_chapters ADD COLUMN revision INTEGER NOT NULL DEFAULT 1")


def _migrate_v2_to_v3(connection: sqlite3.Connection) -> None:
    """Add the existing canon workflow, version, and retrieval structures."""
    _execute_sql_statements(connection, V3_SCHEMA)
    # The index is derived data; clearing it avoids serving vectors built by
    # a pre-migration retrieval layout. Rebuilding is an explicit admin action.
    connection.execute("DELETE FROM semantic_chunks")
    connection.execute("DELETE FROM semantic_index_state")


def _migrate_v3_to_v4(connection: sqlite3.Connection) -> None:
    """Add a chapter-scoped index for commit history diagnostics."""
    connection.execute(V4_INDEX_SQL)


def _migrate_v4_to_v5(connection: sqlite3.Connection) -> None:
    # Preserve old vectors, but absence of a manifest requires an explicit rebuild.
    _execute_sql_statements(connection, INDEX_MANIFEST_SCHEMA)
    connection.execute("DELETE FROM semantic_index_manifest")


class ReadOnlyDatabase(Database):
    """Inspection adapter: never create a database, migrate it, or write to it."""

    def initialize(self) -> None:
        status = self.schema_status()
        if status["schema_version"] != CURRENT_SCHEMA_VERSION:
            raise DatabaseSchemaError("schema_incompatible", "Inspection requires a current schema.")

    def connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(f"{self.path.resolve().as_uri()}?mode=ro", uri=True)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA query_only=ON")
        return connection


MIGRATIONS: dict[int, Callable[[sqlite3.Connection], None]] = {
    1: _migrate_v1_to_v2,
    2: _migrate_v2_to_v3,
    3: _migrate_v3_to_v4,
    4: _migrate_v4_to_v5,
}
