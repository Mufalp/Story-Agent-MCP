import sqlite3
from pathlib import Path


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

CREATE INDEX IF NOT EXISTS idx_character_facts_character
    ON character_facts(character_id, id);
CREATE INDEX IF NOT EXISTS idx_story_events_timeline
    ON story_events(event_at, id);
CREATE INDEX IF NOT EXISTS idx_story_events_chapter
    ON story_events(chapter_id);
CREATE INDEX IF NOT EXISTS idx_story_events_character
    ON story_events(character_id);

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


class Database:
    """Owns SQLite setup while keeping SQL concerns out of domain models."""

    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)

    def initialize(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.connect() as connection:
            connection.executescript(SCHEMA)
            chapter_columns = {
                row["name"]
                for row in connection.execute("PRAGMA table_info(chapters)")
            }
            if "summary" not in chapter_columns:
                connection.execute(
                    "ALTER TABLE chapters "
                    "ADD COLUMN summary TEXT NOT NULL DEFAULT ''"
                )
            try:
                connection.execute(
                    """CREATE UNIQUE INDEX IF NOT EXISTS
                       idx_relationships_undirected_pair
                       ON relationships(
                           min(source_character_id, target_character_id),
                           max(source_character_id, target_character_id)
                       )"""
                )
            except sqlite3.IntegrityError:
                # Preserve readable legacy databases that already contain both
                # directions. The domain write path will report that pair as a
                # structured conflict instead of mutating it ambiguously.
                pass

    def connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.path)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        return connection
