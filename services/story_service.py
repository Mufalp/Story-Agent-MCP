import sqlite3
from datetime import datetime, timezone

from database import Database
from models import Character, CharacterFact, Chapter, LoreEntry, Relationship, StoryEvent


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _serialize(value: datetime) -> str:
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("datetime values must include a timezone")
    return value.astimezone(timezone.utc).isoformat()


def _deserialize(value: str) -> datetime:
    return datetime.fromisoformat(value)


def _required(value: str, field_name: str) -> str:
    cleaned = value.strip()
    if not cleaned:
        raise ValueError(f"{field_name} must not be empty")
    return cleaned


class StoryService:
    def __init__(self, database: Database) -> None:
        self.database = database
        self.database.initialize()

    def create_character(self, name: str, description: str = "") -> Character:
        timestamp = _serialize(_now())
        with self.database.connect() as connection:
            cursor = connection.execute(
                "INSERT INTO characters (name, description, created_at) VALUES (?, ?, ?)",
                (_required(name, "name"), description.strip(), timestamp),
            )
            row = connection.execute(
                "SELECT * FROM characters WHERE id = ?", (cursor.lastrowid,)
            ).fetchone()
        return self._character(row)

    def create_character_if_new(
        self, name: str, description: str = ""
    ) -> tuple[Character, bool]:
        """Create a character once or return an exact existing definition."""
        cleaned_name = _required(name, "name")
        cleaned_description = description.strip()
        timestamp = _serialize(_now())
        with self.database.connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            row = connection.execute(
                """SELECT * FROM characters
                   WHERE name = ? COLLATE NOCASE ORDER BY id LIMIT 1""",
                (cleaned_name,),
            ).fetchone()
            if row is not None:
                character = self._character(row)
                if character.description != cleaned_description:
                    raise ValueError(
                        f"character '{character.name}' already exists with a "
                        "different description"
                    )
                return character, False
            cursor = connection.execute(
                "INSERT INTO characters (name, description, created_at) "
                "VALUES (?, ?, ?)",
                (cleaned_name, cleaned_description, timestamp),
            )
            row = connection.execute(
                "SELECT * FROM characters WHERE id = ?", (cursor.lastrowid,)
            ).fetchone()
        return self._character(row), True

    def get_character(self, character_id: int) -> Character | None:
        with self.database.connect() as connection:
            row = connection.execute(
                "SELECT * FROM characters WHERE id = ?", (character_id,)
            ).fetchone()
        return self._character(row) if row else None

    def get_character_by_name(self, name: str) -> Character | None:
        name = _required(name, "name")
        with self.database.connect() as connection:
            row = connection.execute(
                """SELECT * FROM characters
                   WHERE name = ? COLLATE NOCASE ORDER BY id LIMIT 1""",
                (name,),
            ).fetchone()
        return self._character(row) if row else None

    def list_characters(self) -> list[Character]:
        with self.database.connect() as connection:
            rows = connection.execute(
                "SELECT * FROM characters ORDER BY name COLLATE NOCASE, id"
            ).fetchall()
        return [self._character(row) for row in rows]

    def add_character_fact(self, character_id: int, fact: str) -> CharacterFact:
        timestamp = _serialize(_now())
        with self.database.connect() as connection:
            cursor = connection.execute(
                "INSERT INTO character_facts (character_id, fact, created_at) VALUES (?, ?, ?)",
                (character_id, _required(fact, "fact"), timestamp),
            )
            row = connection.execute(
                "SELECT * FROM character_facts WHERE id = ?", (cursor.lastrowid,)
            ).fetchone()
        return self._character_fact(row)

    def add_character_fact_if_new(
        self, character_id: int, fact: str
    ) -> tuple[CharacterFact, bool]:
        """Add a fact once, comparing trimmed text case-insensitively."""
        cleaned_fact = _required(fact, "fact")
        timestamp = _serialize(_now())
        with self.database.connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            if connection.execute(
                "SELECT 1 FROM characters WHERE id = ?", (character_id,)
            ).fetchone() is None:
                raise LookupError(f"character id {character_id} does not exist")
            rows = connection.execute(
                "SELECT * FROM character_facts WHERE character_id = ? ORDER BY id",
                (character_id,),
            ).fetchall()
            for row in rows:
                if row["fact"].strip().casefold() == cleaned_fact.casefold():
                    return self._character_fact(row), False
            cursor = connection.execute(
                "INSERT INTO character_facts "
                "(character_id, fact, created_at) VALUES (?, ?, ?)",
                (character_id, cleaned_fact, timestamp),
            )
            row = connection.execute(
                "SELECT * FROM character_facts WHERE id = ?", (cursor.lastrowid,)
            ).fetchone()
        return self._character_fact(row), True

    def list_character_facts(self, character_id: int) -> list[CharacterFact]:
        with self.database.connect() as connection:
            rows = connection.execute(
                "SELECT * FROM character_facts WHERE character_id = ? ORDER BY id",
                (character_id,),
            ).fetchall()
        return [self._character_fact(row) for row in rows]

    def create_chapter(
        self, number: int, title: str, content: str, summary: str = ""
    ) -> Chapter:
        if number <= 0:
            raise ValueError("number must be greater than zero")
        timestamp = _serialize(_now())
        with self.database.connect() as connection:
            cursor = connection.execute(
                """INSERT INTO chapters
                   (number, title, content, summary, created_at, updated_at)
                   VALUES (?, ?, ?, ?, ?, ?)""",
                (
                    number,
                    _required(title, "title"),
                    content,
                    summary.strip(),
                    timestamp,
                    timestamp,
                ),
            )
            row = connection.execute(
                "SELECT * FROM chapters WHERE id = ?", (cursor.lastrowid,)
            ).fetchone()
        return self._chapter(row)

    def save_chapter(
        self,
        number: int,
        title: str,
        content: str,
        summary: str = "",
        *,
        allow_update: bool = True,
    ) -> Chapter:
        if number <= 0:
            raise ValueError("number must be greater than zero")
        timestamp = _serialize(_now())
        cleaned_title = _required(title, "title")
        cleaned_summary = summary.strip()
        with self.database.connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            existing = connection.execute(
                "SELECT * FROM chapters WHERE number = ?", (number,)
            ).fetchone()
            if existing is not None and not allow_update:
                raise ValueError(f"chapter {number} already exists")
            if existing is None:
                connection.execute(
                    """INSERT INTO chapters
                       (number, title, content, summary, created_at, updated_at)
                       VALUES (?, ?, ?, ?, ?, ?)""",
                    (
                        number,
                        cleaned_title,
                        content,
                        cleaned_summary,
                        timestamp,
                        timestamp,
                    ),
                )
            else:
                connection.execute(
                    """UPDATE chapters
                       SET title = ?, content = ?, summary = ?, updated_at = ?
                       WHERE number = ?""",
                    (cleaned_title, content, cleaned_summary, timestamp, number),
                )
            row = connection.execute(
                "SELECT * FROM chapters WHERE number = ?", (number,)
            ).fetchone()
        return self._chapter(row)

    def get_chapter(self, chapter_id: int) -> Chapter | None:
        with self.database.connect() as connection:
            row = connection.execute(
                "SELECT * FROM chapters WHERE id = ?", (chapter_id,)
            ).fetchone()
        return self._chapter(row) if row else None

    def get_chapter_by_number(self, number: int) -> Chapter | None:
        if number <= 0:
            raise ValueError("number must be greater than zero")
        with self.database.connect() as connection:
            row = connection.execute(
                "SELECT * FROM chapters WHERE number = ?", (number,)
            ).fetchone()
        return self._chapter(row) if row else None

    def list_chapters(self) -> list[Chapter]:
        with self.database.connect() as connection:
            rows = connection.execute(
                "SELECT * FROM chapters ORDER BY number, id"
            ).fetchall()
        return [self._chapter(row) for row in rows]

    def get_recent_chapters(
        self, count: int, up_to_number: int | None = None
    ) -> list[Chapter]:
        if count <= 0:
            raise ValueError("count must be greater than zero")
        if count > 100:
            raise ValueError("count must not be greater than 100")
        if up_to_number is not None and up_to_number <= 0:
            raise ValueError("up_to_number must be greater than zero")

        where_clause = "WHERE number <= ?" if up_to_number is not None else ""
        parameters = (
            (up_to_number, count) if up_to_number is not None else (count,)
        )
        with self.database.connect() as connection:
            rows = connection.execute(
                f"""SELECT * FROM chapters {where_clause}
                    ORDER BY number DESC, id DESC LIMIT ?""",
                parameters,
            ).fetchall()
        return [self._chapter(row) for row in rows]

    def add_story_event(
        self,
        description: str,
        event_at: datetime,
        chapter_id: int | None = None,
        character_id: int | None = None,
    ) -> StoryEvent:
        created_at = _serialize(_now())
        with self.database.connect() as connection:
            cursor = connection.execute(
                """INSERT INTO story_events
                   (description, event_at, chapter_id, character_id, created_at)
                   VALUES (?, ?, ?, ?, ?)""",
                (
                    _required(description, "description"),
                    _serialize(event_at),
                    chapter_id,
                    character_id,
                    created_at,
                ),
            )
            row = connection.execute(
                "SELECT * FROM story_events WHERE id = ?", (cursor.lastrowid,)
            ).fetchone()
        return self._story_event(row)

    def add_story_event_if_new(
        self,
        description: str,
        event_at: datetime,
        chapter_id: int | None = None,
        character_id: int | None = None,
    ) -> tuple[StoryEvent, bool]:
        """Add an event idempotently using its complete canonical identity."""
        cleaned_description = _required(description, "description")
        serialized_event_at = _serialize(event_at)
        created_at = _serialize(_now())
        with self.database.connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            if chapter_id is not None and connection.execute(
                "SELECT 1 FROM chapters WHERE id = ?", (chapter_id,)
            ).fetchone() is None:
                raise LookupError(f"chapter id {chapter_id} does not exist")
            if character_id is not None and connection.execute(
                "SELECT 1 FROM characters WHERE id = ?", (character_id,)
            ).fetchone() is None:
                raise LookupError(f"character id {character_id} does not exist")
            row = connection.execute(
                """SELECT * FROM story_events
                   WHERE description = ? COLLATE NOCASE
                     AND event_at = ?
                     AND chapter_id IS ?
                     AND character_id IS ?
                   ORDER BY id LIMIT 1""",
                (
                    cleaned_description,
                    serialized_event_at,
                    chapter_id,
                    character_id,
                ),
            ).fetchone()
            if row is not None:
                return self._story_event(row), False
            cursor = connection.execute(
                """INSERT INTO story_events
                   (description, event_at, chapter_id, character_id, created_at)
                   VALUES (?, ?, ?, ?, ?)""",
                (
                    cleaned_description,
                    serialized_event_at,
                    chapter_id,
                    character_id,
                    created_at,
                ),
            )
            row = connection.execute(
                "SELECT * FROM story_events WHERE id = ?", (cursor.lastrowid,)
            ).fetchone()
        return self._story_event(row), True

    def get_timeline_events(
        self,
        start_chapter: int | None = None,
        end_chapter: int | None = None,
    ) -> list[StoryEvent]:
        if start_chapter is not None and start_chapter <= 0:
            raise ValueError("start_chapter must be greater than zero")
        if end_chapter is not None and end_chapter <= 0:
            raise ValueError("end_chapter must be greater than zero")
        if (
            start_chapter is not None
            and end_chapter is not None
            and start_chapter > end_chapter
        ):
            raise ValueError("start_chapter must not be greater than end_chapter")

        conditions: list[str] = []
        parameters: list[int] = []
        if start_chapter is not None:
            conditions.append("chapters.number >= ?")
            parameters.append(start_chapter)
        if end_chapter is not None:
            conditions.append("chapters.number <= ?")
            parameters.append(end_chapter)

        where_clause = f"WHERE {' AND '.join(conditions)}" if conditions else ""
        with self.database.connect() as connection:
            rows = connection.execute(
                f"""SELECT story_events.* FROM story_events
                    LEFT JOIN chapters ON chapters.id = story_events.chapter_id
                    {where_clause}
                    ORDER BY story_events.event_at, story_events.id""",
                parameters,
            ).fetchall()
        return [self._story_event(row) for row in rows]

    def save_relationship(
        self,
        source_character_id: int,
        target_character_id: int,
        relationship_type: str,
        description: str = "",
    ) -> Relationship:
        timestamp = _serialize(_now())
        with self.database.connect() as connection:
            connection.execute(
                """INSERT INTO relationships
                   (source_character_id, target_character_id, relationship_type,
                    description, created_at, updated_at)
                   VALUES (?, ?, ?, ?, ?, ?)
                   ON CONFLICT(source_character_id, target_character_id) DO UPDATE SET
                       relationship_type = excluded.relationship_type,
                       description = excluded.description,
                       updated_at = excluded.updated_at""",
                (
                    source_character_id,
                    target_character_id,
                    _required(relationship_type, "relationship_type"),
                    description.strip(),
                    timestamp,
                    timestamp,
                ),
            )
            row = connection.execute(
                """SELECT * FROM relationships
                   WHERE source_character_id = ? AND target_character_id = ?""",
                (source_character_id, target_character_id),
            ).fetchone()
        return self._relationship(row)

    def get_relationship(
        self, source_character_id: int, target_character_id: int
    ) -> Relationship | None:
        with self.database.connect() as connection:
            row = connection.execute(
                """SELECT * FROM relationships
                   WHERE source_character_id = ? AND target_character_id = ?""",
                (source_character_id, target_character_id),
            ).fetchone()
        return self._relationship(row) if row else None

    def update_relationship(
        self,
        character_a_id: int,
        character_b_id: int,
        relationship_type: str,
        description: str = "",
    ) -> tuple[Relationship, str]:
        """Create or update one relationship for an unordered character pair."""
        if character_a_id == character_b_id:
            raise ValueError("relationship characters must be different")
        cleaned_type = _required(relationship_type, "relationship_type")
        cleaned_description = description.strip()
        timestamp = _serialize(_now())
        with self.database.connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            found_ids = {
                row["id"]
                for row in connection.execute(
                    "SELECT id FROM characters WHERE id IN (?, ?)",
                    (character_a_id, character_b_id),
                )
            }
            missing_ids = {character_a_id, character_b_id} - found_ids
            if missing_ids:
                missing = min(missing_ids)
                raise LookupError(f"character id {missing} does not exist")
            rows = connection.execute(
                """SELECT * FROM relationships
                   WHERE (source_character_id = ? AND target_character_id = ?)
                      OR (source_character_id = ? AND target_character_id = ?)
                   ORDER BY id""",
                (
                    character_a_id,
                    character_b_id,
                    character_b_id,
                    character_a_id,
                ),
            ).fetchall()
            if len(rows) > 1:
                raise ValueError(
                    "conflicting relationship rows already exist for this pair"
                )
            if rows:
                existing = self._relationship(rows[0])
                if (
                    existing.relationship_type == cleaned_type
                    and existing.description == cleaned_description
                ):
                    return existing, "unchanged"
                connection.execute(
                    """UPDATE relationships
                       SET relationship_type = ?, description = ?, updated_at = ?
                       WHERE id = ?""",
                    (cleaned_type, cleaned_description, timestamp, existing.id),
                )
                action = "updated"
                relationship_id = existing.id
            else:
                source_id, target_id = sorted((character_a_id, character_b_id))
                cursor = connection.execute(
                    """INSERT INTO relationships
                       (source_character_id, target_character_id, relationship_type,
                        description, created_at, updated_at)
                       VALUES (?, ?, ?, ?, ?, ?)""",
                    (
                        source_id,
                        target_id,
                        cleaned_type,
                        cleaned_description,
                        timestamp,
                        timestamp,
                    ),
                )
                action = "created"
                relationship_id = cursor.lastrowid
            row = connection.execute(
                "SELECT * FROM relationships WHERE id = ?", (relationship_id,)
            ).fetchone()
        return self._relationship(row), action

    def create_lore(self, title: str, content: str) -> LoreEntry:
        timestamp = _serialize(_now())
        with self.database.connect() as connection:
            cursor = connection.execute(
                """INSERT INTO lore_entries
                   (title, content, created_at, updated_at) VALUES (?, ?, ?, ?)""",
                (
                    _required(title, "title"),
                    _required(content, "content"),
                    timestamp,
                    timestamp,
                ),
            )
            row = connection.execute(
                "SELECT * FROM lore_entries WHERE id = ?", (cursor.lastrowid,)
            ).fetchone()
        return self._lore_entry(row)

    def create_lore_if_new(
        self, title: str, content: str
    ) -> tuple[LoreEntry, bool]:
        """Create lore once for an exact normalized title/content pair."""
        cleaned_title = _required(title, "title")
        cleaned_content = _required(content, "content")
        timestamp = _serialize(_now())
        with self.database.connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            rows = connection.execute(
                "SELECT * FROM lore_entries ORDER BY id"
            ).fetchall()
            for row in rows:
                if (
                    row["title"].strip().casefold() == cleaned_title.casefold()
                    and row["content"].strip().casefold()
                    == cleaned_content.casefold()
                ):
                    return self._lore_entry(row), False
            cursor = connection.execute(
                """INSERT INTO lore_entries
                   (title, content, created_at, updated_at) VALUES (?, ?, ?, ?)""",
                (cleaned_title, cleaned_content, timestamp, timestamp),
            )
            row = connection.execute(
                "SELECT * FROM lore_entries WHERE id = ?", (cursor.lastrowid,)
            ).fetchone()
        return self._lore_entry(row), True

    def search_lore(self, query: str) -> list[LoreEntry]:
        query = _required(query, "query")
        with self.database.connect() as connection:
            rows = connection.execute(
                """SELECT * FROM lore_entries
                   WHERE instr(lower(title), lower(?)) > 0
                      OR instr(lower(content), lower(?)) > 0
                   ORDER BY title COLLATE NOCASE, id""",
                (query, query),
            ).fetchall()
        return [self._lore_entry(row) for row in rows]

    def list_lore_entries(self) -> list[LoreEntry]:
        with self.database.connect() as connection:
            rows = connection.execute(
                "SELECT * FROM lore_entries ORDER BY title COLLATE NOCASE, id"
            ).fetchall()
        return [self._lore_entry(row) for row in rows]

    @staticmethod
    def _character(row: sqlite3.Row) -> Character:
        return Character(
            row["id"],
            row["name"],
            row["description"],
            _deserialize(row["created_at"]),
        )

    @staticmethod
    def _character_fact(row: sqlite3.Row) -> CharacterFact:
        return CharacterFact(
            row["id"],
            row["character_id"],
            row["fact"],
            _deserialize(row["created_at"]),
        )

    @staticmethod
    def _chapter(row: sqlite3.Row) -> Chapter:
        return Chapter(
            row["id"],
            row["number"],
            row["title"],
            row["content"],
            row["summary"],
            _deserialize(row["created_at"]),
            _deserialize(row["updated_at"]),
        )

    @staticmethod
    def _story_event(row: sqlite3.Row) -> StoryEvent:
        return StoryEvent(
            row["id"],
            row["description"],
            _deserialize(row["event_at"]),
            row["chapter_id"],
            row["character_id"],
            _deserialize(row["created_at"]),
        )

    @staticmethod
    def _relationship(row: sqlite3.Row) -> Relationship:
        return Relationship(
            row["id"],
            row["source_character_id"],
            row["target_character_id"],
            row["relationship_type"],
            row["description"],
            _deserialize(row["created_at"]),
            _deserialize(row["updated_at"]),
        )

    @staticmethod
    def _lore_entry(row: sqlite3.Row) -> LoreEntry:
        return LoreEntry(
            row["id"],
            row["title"],
            row["content"],
            _deserialize(row["created_at"]),
            _deserialize(row["updated_at"]),
        )
