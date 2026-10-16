import hashlib
import json
import sqlite3
from datetime import datetime, timezone
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from models import DraftChapter, PendingStoryChange, StoryMetadata
from database import CURRENT_SCHEMA_VERSION

from .story_service import StoryService


MAX_DRAFT_CHARACTERS = 2_000_000
MAX_APPEND_CHARACTERS = 50_000
MAX_SUMMARY_CHARACTERS = 5_000
MAX_RECENT_EXCERPT_CHARACTERS = 8_000
MAX_SEGMENT_CHARACTERS = 8_000
MAX_PENDING_CHANGES_PER_CALL = 30
MAX_CONTEXT_PENDING_CHANGES = 30
MAX_VERSION_RESULTS = 50
MAX_RECENT_CANON_CHANGES = 20
MAX_COMMIT_SUMMARY_CHARACTERS = 1_000
MAX_DELTA_TEXT_CHARACTERS = 500

CANONICAL_TABLE_COLUMNS: dict[str, tuple[str, ...]] = {
    "story_metadata": (
        "id", "title", "premise", "genre", "tone", "setting_summary",
        "created_at", "updated_at",
    ),
    "characters": ("id", "name", "description", "created_at"),
    "character_facts": ("id", "character_id", "fact", "created_at"),
    "chapters": (
        "id", "number", "title", "content", "summary", "created_at", "updated_at",
    ),
    "story_events": (
        "id", "description", "event_at", "chapter_id", "character_id", "created_at",
    ),
    "relationships": (
        "id", "source_character_id", "target_character_id", "relationship_type",
        "description", "created_at", "updated_at",
    ),
    "lore_entries": ("id", "title", "content", "created_at", "updated_at"),
}


class StoryInitializationError(ValueError):
    """A stable domain error for safe setup refusal."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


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


class InitialLoreEntry(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    topic: str = Field(min_length=1, max_length=200)
    content: str = Field(min_length=1, max_length=20_000)


class InitialStoryEvent(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    description: str = Field(min_length=1, max_length=1_000)
    event_at: datetime

    @field_validator("event_at")
    @classmethod
    def require_timezone(cls, value: datetime) -> datetime:
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("event_at must include a timezone")
        return value


class NewStorySetup(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    title: str = Field(min_length=1, max_length=200)
    premise: str = Field(min_length=1, max_length=5_000)
    genre: str = Field(min_length=1, max_length=200)
    tone: str = Field(min_length=1, max_length=200)
    setting_summary: str = Field(min_length=1, max_length=5_000)
    main_character_name: str = Field(min_length=1, max_length=100)
    main_character_description: str = Field(default="", max_length=600)
    initial_character_facts: list[str] = Field(default_factory=list, max_length=20)
    initial_lore_entries: list[InitialLoreEntry] = Field(
        default_factory=list, max_length=20
    )
    opening_event: InitialStoryEvent | None = None

    @field_validator("initial_character_facts")
    @classmethod
    def validate_facts(cls, values: list[str]) -> list[str]:
        result: list[str] = []
        for value in values:
            cleaned = value.strip()
            if not cleaned:
                raise ValueError("initial character facts must not be empty")
            if len(cleaned) > 1_000:
                raise ValueError("initial character facts must not exceed 1000 characters")
            result.append(cleaned)
        return result


class PendingChangeBase(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    evidence: str = Field(min_length=1, max_length=500)


class PendingNewCharacter(PendingChangeBase):
    type: Literal["new_character"]
    name: str = Field(min_length=1, max_length=100)
    description: str = Field(default="", max_length=600)


class PendingCharacterFact(PendingChangeBase):
    type: Literal["character_fact"]
    character: str = Field(min_length=1, max_length=100)
    fact: str = Field(min_length=1, max_length=1_000)


class PendingRelationship(PendingChangeBase):
    type: Literal["relationship"]
    character_a: str = Field(min_length=1, max_length=100)
    character_b: str = Field(min_length=1, max_length=100)
    relationship_type: str = Field(min_length=1, max_length=100)
    description: str = Field(default="", max_length=2_000)


class PendingLore(PendingChangeBase):
    type: Literal["lore"]
    topic: str = Field(min_length=1, max_length=200)
    content: str = Field(min_length=1, max_length=20_000)


class PendingEvent(PendingChangeBase):
    type: Literal["event"]
    description: str = Field(min_length=1, max_length=1_000)
    event_at: datetime
    character_name: str | None = Field(default=None, max_length=100)

    @field_validator("event_at")
    @classmethod
    def require_timezone(cls, value: datetime) -> datetime:
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("event_at must include a timezone")
        return value


PendingChange = Annotated[
    PendingNewCharacter
    | PendingCharacterFact
    | PendingRelationship
    | PendingLore
    | PendingEvent,
    Field(discriminator="type"),
]


class PendingChangeBatch(BaseModel):
    model_config = ConfigDict(extra="forbid")

    changes: list[PendingChange] = Field(
        min_length=1, max_length=MAX_PENDING_CHANGES_PER_CALL
    )


class StoryWorkspaceService:
    """Owns setup, non-canonical drafts, and atomic promotion into canon."""

    def __init__(self, story_service: StoryService) -> None:
        self.story_service = story_service
        self.database = story_service.database

    def initialize_story(self, setup: NewStorySetup) -> dict[str, object]:
        timestamp = _serialize(_now())
        with self.database.connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            if connection.execute("SELECT 1 FROM story_metadata WHERE id = 1").fetchone():
                raise StoryInitializationError(
                    "story_already_initialized",
                    "This story database is already initialized.",
                )
            canonical_count = sum(
                connection.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
                for table in (
                    "characters",
                    "character_facts",
                    "chapters",
                    "story_events",
                    "relationships",
                    "lore_entries",
                )
            )
            if canonical_count:
                raise StoryInitializationError(
                    "story_database_not_empty",
                    "This database already contains canonical story data and cannot "
                    "be initialized or overwritten.",
                )

            self._set_revision_suppressed(connection, True)

            connection.execute(
                """INSERT INTO story_metadata
                   (id, title, premise, genre, tone, setting_summary,
                    created_at, updated_at)
                   VALUES (1, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    setup.title,
                    setup.premise,
                    setup.genre,
                    setup.tone,
                    setup.setting_summary,
                    timestamp,
                    timestamp,
                ),
            )
            cursor = connection.execute(
                "INSERT INTO characters (name, description, created_at) VALUES (?, ?, ?)",
                (
                    setup.main_character_name,
                    setup.main_character_description,
                    timestamp,
                ),
            )
            character_id = int(cursor.lastrowid)
            seen_facts: set[str] = set()
            fact_count = 0
            for fact in setup.initial_character_facts:
                if fact.casefold() in seen_facts:
                    continue
                seen_facts.add(fact.casefold())
                connection.execute(
                    "INSERT INTO character_facts (character_id, fact, created_at) "
                    "VALUES (?, ?, ?)",
                    (character_id, fact, timestamp),
                )
                fact_count += 1
            for entry in setup.initial_lore_entries:
                connection.execute(
                    "INSERT INTO lore_entries (title, content, created_at, updated_at) "
                    "VALUES (?, ?, ?, ?)",
                    (entry.topic, entry.content, timestamp, timestamp),
                )
            if setup.opening_event is not None:
                connection.execute(
                    """INSERT INTO story_events
                       (description, event_at, chapter_id, character_id, created_at)
                       VALUES (?, ?, NULL, ?, ?)""",
                    (
                        setup.opening_event.description,
                        _serialize(setup.opening_event.event_at),
                        character_id,
                        timestamp,
                    ),
                )
            canon_revision = self._advance_canon_revision(connection)
            self._set_revision_suppressed(connection, False)

        return {
            "ok": True,
            "story": self.get_metadata(),
            "main_character": setup.main_character_name,
            "initial_fact_count": fact_count,
            "initial_lore_count": len(setup.initial_lore_entries),
            "opening_event_created": setup.opening_event is not None,
            "canon_revision": canon_revision,
        }

    def initialization_block_reason(self) -> str | None:
        """Explain why the setup wizard must not write to this database."""
        with self.database.connect() as connection:
            if connection.execute(
                "SELECT 1 FROM story_metadata WHERE id = 1"
            ).fetchone():
                return (
                    "this database already contains an initialized story; choose "
                    "a new --database path for a separate story"
                )
            for table in (
                "characters",
                "character_facts",
                "chapters",
                "story_events",
                "relationships",
                "lore_entries",
            ):
                if connection.execute(f"SELECT 1 FROM {table} LIMIT 1").fetchone():
                    return (
                        "this database already contains canonical story data; "
                        "choose a new --database path instead of overwriting it"
                    )
        return None

    def get_metadata(self) -> StoryMetadata | None:
        with self.database.connect() as connection:
            row = connection.execute(
                "SELECT * FROM story_metadata WHERE id = 1"
            ).fetchone()
        return self._metadata(row) if row else None

    def get_current_draft(self) -> DraftChapter | None:
        with self.database.connect() as connection:
            row = connection.execute(
                """SELECT * FROM draft_chapters
                   WHERE status IN ('in_progress', 'ready_for_commit')
                   ORDER BY id DESC LIMIT 1"""
            ).fetchone()
        return self._draft(row) if row else None

    def save_draft(
        self,
        chapter_number: int,
        title: str,
        content: str,
        summary_so_far: str = "",
    ) -> DraftChapter:
        if chapter_number <= 0:
            raise ValueError("chapter_number must be greater than zero")
        cleaned_title = _required(title, "title")
        cleaned_summary = summary_so_far.strip()
        if len(content) > MAX_DRAFT_CHARACTERS:
            raise ValueError(
                f"draft content must not exceed {MAX_DRAFT_CHARACTERS} characters"
            )
        if len(cleaned_summary) > MAX_SUMMARY_CHARACTERS:
            raise ValueError(
                f"summary_so_far must not exceed {MAX_SUMMARY_CHARACTERS} characters"
            )
        timestamp = _serialize(_now())
        with self.database.connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            row = self._active_draft_row(connection)
            if row is None:
                draft_id = self._start_draft(
                    connection, chapter_number, cleaned_title, content,
                    cleaned_summary, timestamp,
                )
                row = connection.execute(
                    "SELECT * FROM draft_chapters WHERE id = ?", (draft_id,)
                ).fetchone()
            else:
                self._require_editable_draft(row, chapter_number)
                previous = str(row["content"])
                if not content.startswith(previous):
                    raise ValueError(
                        "save_draft cannot replace or remove autosaved text; provide "
                        "the previous content as an exact prefix or use append_to_draft"
                    )
                connection.execute(
                    """UPDATE draft_chapters
                       SET title = ?, content = ?, summary_so_far = ?,
                           revision = revision + 1, updated_at = ?
                       WHERE id = ?""",
                    (cleaned_title, content, cleaned_summary, timestamp, row["id"]),
                )
                row = connection.execute(
                    "SELECT * FROM draft_chapters WHERE id = ?", (row["id"],)
                ).fetchone()
        return self._draft(row)

    def append_to_draft(
        self,
        chapter_number: int,
        title: str,
        content_chunk: str,
        summary_so_far: str | None = None,
        separator: str = "\n\n",
    ) -> DraftChapter:
        if chapter_number <= 0:
            raise ValueError("chapter_number must be greater than zero")
        cleaned_title = _required(title, "title")
        if not content_chunk:
            raise ValueError("content_chunk must not be empty")
        if len(content_chunk) > MAX_APPEND_CHARACTERS:
            raise ValueError(
                f"content_chunk must not exceed {MAX_APPEND_CHARACTERS} characters"
            )
        if len(separator) > 20:
            raise ValueError("separator must not exceed 20 characters")
        cleaned_summary = summary_so_far.strip() if summary_so_far is not None else None
        if cleaned_summary is not None and len(cleaned_summary) > MAX_SUMMARY_CHARACTERS:
            raise ValueError(
                f"summary_so_far must not exceed {MAX_SUMMARY_CHARACTERS} characters"
            )
        timestamp = _serialize(_now())
        with self.database.connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            row = self._active_draft_row(connection)
            if row is None:
                draft_id = self._start_draft(
                    connection, chapter_number, cleaned_title, content_chunk,
                    cleaned_summary or "", timestamp,
                )
            else:
                self._require_editable_draft(row, chapter_number)
                prior = str(row["content"])
                new_content = prior + (separator if prior else "") + content_chunk
                if len(new_content) > MAX_DRAFT_CHARACTERS:
                    raise ValueError(
                        f"draft content must not exceed {MAX_DRAFT_CHARACTERS} characters"
                    )
                if cleaned_summary is None:
                    connection.execute(
                        "UPDATE draft_chapters SET title = ?, content = ?, "
                        "revision = revision + 1, updated_at = ? "
                        "WHERE id = ?",
                        (cleaned_title, new_content, timestamp, row["id"]),
                    )
                else:
                    connection.execute(
                        """UPDATE draft_chapters
                           SET title = ?, content = ?, summary_so_far = ?,
                               revision = revision + 1, updated_at = ?
                           WHERE id = ?""",
                        (
                            cleaned_title,
                            new_content,
                            cleaned_summary,
                            timestamp,
                            row["id"],
                        ),
                    )
                draft_id = int(row["id"])
            row = connection.execute(
                "SELECT * FROM draft_chapters WHERE id = ?", (draft_id,)
            ).fetchone()
        return self._draft(row)

    def replace_current_draft(
        self,
        content: str,
        expected_revision: int,
        summary_so_far: str | None = None,
    ) -> DraftChapter:
        """Replace only editable draft text using optimistic revision checking."""
        if expected_revision <= 0:
            raise ValueError("expected_revision must be greater than zero")
        if len(content) > MAX_DRAFT_CHARACTERS:
            raise ValueError(
                f"draft content must not exceed {MAX_DRAFT_CHARACTERS} characters"
            )
        cleaned_summary = summary_so_far.strip() if summary_so_far is not None else None
        if cleaned_summary is not None and len(cleaned_summary) > MAX_SUMMARY_CHARACTERS:
            raise ValueError(
                f"summary_so_far must not exceed {MAX_SUMMARY_CHARACTERS} characters"
            )
        timestamp = _serialize(_now())
        with self.database.connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            row = self._active_draft_row(connection)
            if row is None:
                raise ValueError("there is no active draft")
            if row["status"] != "in_progress":
                raise ValueError("a ready-for-commit draft can no longer be edited")
            actual_revision = int(row["revision"])
            if actual_revision != expected_revision:
                raise ValueError(
                    "draft revision conflict: expected "
                    f"{expected_revision}, current revision is {actual_revision}"
                )
            if cleaned_summary is None:
                connection.execute(
                    """UPDATE draft_chapters
                       SET content = ?, revision = revision + 1, updated_at = ?
                       WHERE id = ?""",
                    (content, timestamp, row["id"]),
                )
            else:
                connection.execute(
                    """UPDATE draft_chapters
                       SET content = ?, summary_so_far = ?,
                           revision = revision + 1, updated_at = ?
                       WHERE id = ?""",
                    (content, cleaned_summary, timestamp, row["id"]),
                )
            row = connection.execute(
                "SELECT * FROM draft_chapters WHERE id = ?", (row["id"],)
            ).fetchone()
        return self._draft(row)

    def get_draft_segment(self, start: int = 0, max_characters: int = 4_000) -> dict[str, object]:
        if start < 0:
            raise ValueError("start must not be negative")
        if max_characters <= 0 or max_characters > MAX_SEGMENT_CHARACTERS:
            raise ValueError(
                f"max_characters must be between 1 and {MAX_SEGMENT_CHARACTERS}"
            )
        draft = self.get_current_draft()
        if draft is None:
            return {"found": False, "text": "", "has_more": False}
        text = draft.content[start : start + max_characters]
        next_start = start + len(text)
        return {
            "found": True,
            "draft_id": draft.id,
            "revision": draft.revision,
            "chapter_number": draft.chapter_number,
            "start": start,
            "next_start": next_start,
            "total_characters": len(draft.content),
            "has_more": next_start < len(draft.content),
            "text": text,
        }

    def get_current_draft_context(self) -> dict[str, object]:
        draft = self.get_current_draft()
        if draft is None:
            return {"found": False, "draft": None, "pending_changes": []}
        changes = self.list_pending_changes(draft.id)
        bounded = changes[:MAX_CONTEXT_PENDING_CHANGES]
        return {
            "found": True,
            "draft": {
                "id": draft.id,
                "chapter_number": draft.chapter_number,
                "title": draft.title,
                "status": draft.status,
                "summary_so_far": draft.summary_so_far,
                "revision": draft.revision,
                "recent_excerpt": draft.content[-MAX_RECENT_EXCERPT_CHARACTERS:],
                "content_characters": len(draft.content),
                "updated_at": draft.updated_at.isoformat(),
            },
            "pending_changes": [self._pending_payload(item) for item in bounded],
            "pending_change_count": len(changes),
            "pending_changes_truncated": len(changes) > len(bounded),
        }

    def save_pending_changes(
        self, changes: list[PendingChange]
    ) -> dict[str, object]:
        batch = PendingChangeBatch(changes=changes)
        timestamp = _serialize(_now())
        stored: list[dict[str, object]] = []
        with self.database.connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            draft = self._active_draft_row(connection)
            if draft is None:
                raise ValueError("there is no active draft")
            if draft["status"] != "in_progress":
                raise ValueError("pending changes can only be added to an in-progress draft")
            for change in batch.changes:
                dumped = change.model_dump(mode="json")
                evidence = str(dumped.pop("evidence"))
                change_type = str(dumped.pop("type"))
                payload_json = json.dumps(
                    dumped, sort_keys=True, separators=(",", ":"), ensure_ascii=False
                )
                digest = hashlib.sha256(
                    f"{change_type}\0{payload_json}".encode("utf-8")
                ).hexdigest()
                existing = connection.execute(
                    "SELECT * FROM pending_story_changes WHERE draft_id = ? AND change_hash = ?",
                    (draft["id"], digest),
                ).fetchone()
                if existing is None:
                    cursor = connection.execute(
                        """INSERT INTO pending_story_changes
                           (draft_id, change_type, payload_json, evidence, change_hash,
                            status, created_at, updated_at)
                           VALUES (?, ?, ?, ?, ?, 'pending', ?, ?)""",
                        (
                            draft["id"],
                            change_type,
                            payload_json,
                            evidence,
                            digest,
                            timestamp,
                            timestamp,
                        ),
                    )
                    existing = connection.execute(
                        "SELECT * FROM pending_story_changes WHERE id = ?",
                        (cursor.lastrowid,),
                    ).fetchone()
                    action = "created"
                else:
                    action = "unchanged"
                stored.append({"action": action, **self._pending_payload(self._pending(existing))})
        return {"ok": True, "draft_id": int(draft["id"]), "changes": stored}

    def list_pending_changes(self, draft_id: int | None = None) -> list[PendingStoryChange]:
        with self.database.connect() as connection:
            if draft_id is None:
                draft = self._active_draft_row(connection)
                if draft is None:
                    return []
                draft_id = int(draft["id"])
            rows = connection.execute(
                "SELECT * FROM pending_story_changes WHERE draft_id = ? ORDER BY id",
                (draft_id,),
            ).fetchall()
        return [self._pending(row) for row in rows]

    def mark_draft_ready(self) -> DraftChapter:
        timestamp = _serialize(_now())
        with self.database.connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            row = self._active_draft_row(connection)
            if row is None:
                raise ValueError("there is no active draft")
            if not str(row["content"]).strip():
                raise ValueError("an empty draft cannot be marked ready")
            if row["status"] == "in_progress":
                connection.execute(
                    "UPDATE draft_chapters SET status = 'ready_for_commit', updated_at = ? "
                    "WHERE id = ?",
                    (timestamp, row["id"]),
                )
            row = connection.execute(
                "SELECT * FROM draft_chapters WHERE id = ?", (row["id"],)
            ).fetchone()
        return self._draft(row)

    def discard_current_draft(self) -> DraftChapter:
        timestamp = _serialize(_now())
        with self.database.connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            row = self._active_draft_row(connection)
            if row is None:
                raise ValueError("there is no active draft")
            connection.execute(
                "UPDATE draft_chapters SET status = 'discarded', updated_at = ? WHERE id = ?",
                (timestamp, row["id"]),
            )
            row = connection.execute(
                "SELECT * FROM draft_chapters WHERE id = ?", (row["id"],)
            ).fetchone()
        return self._draft(row)

    def status(self) -> dict[str, object]:
        metadata = self.get_metadata()
        draft = self.get_current_draft()
        chapters = self.story_service.list_chapters()
        pending_count = len(self.list_pending_changes(draft.id)) if draft else 0
        return {
            "initialized": metadata is not None,
            "story_title": metadata.title if metadata else None,
            "latest_canonical_chapter": chapters[-1].number if chapters else None,
            "current_chapter": draft.chapter_number if draft else None,
            "draft_exists": draft is not None,
            "draft_status": draft.status if draft else None,
            "draft_characters": len(draft.content) if draft else 0,
            "draft_last_autosaved_at": draft.updated_at.isoformat() if draft else None,
            "draft_revision": draft.revision if draft else None,
            "committed": False if draft else bool(chapters),
            "pending_change_count": pending_count,
            "canon_revision": self.get_canon_revision(),
            "schema_version": self.database.schema_status()["schema_version"],
            "current_schema_version": CURRENT_SCHEMA_VERSION,
            "migration_required": False,
        }

    def get_canon_revision(self) -> int:
        with self.database.connect() as connection:
            row = connection.execute(
                "SELECT revision FROM canon_state WHERE id = 1"
            ).fetchone()
        return int(row["revision"])

    def commit_current_draft(
        self,
        accepted_change_ids: list[int],
        rejected_change_ids: list[int],
        *,
        continuity_reviewed: bool,
    ) -> dict[str, object]:
        if not continuity_reviewed:
            raise ValueError("continuity_reviewed must be true before commit")
        accepted = set(accepted_change_ids)
        rejected = set(rejected_change_ids)
        if len(accepted) != len(accepted_change_ids) or len(rejected) != len(rejected_change_ids):
            raise ValueError("change id lists must not contain duplicates")
        overlap = accepted & rejected
        if overlap:
            raise ValueError(f"change ids cannot be both accepted and rejected: {sorted(overlap)}")

        timestamp = _serialize(_now())
        applied_counts = {
            "new_character": 0,
            "character_fact": 0,
            "relationship": 0,
            "lore": 0,
            "event": 0,
        }
        skipped_counts = dict.fromkeys(applied_counts, 0)
        with self.database.connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            draft = self._active_draft_row(connection)
            if draft is None:
                raise ValueError("there is no active draft")
            if draft["status"] != "ready_for_commit":
                raise ValueError("draft must be explicitly marked ready before commit")
            rows = connection.execute(
                "SELECT * FROM pending_story_changes WHERE draft_id = ? ORDER BY id",
                (draft["id"],),
            ).fetchall()
            known_ids = {int(row["id"]) for row in rows}
            unknown_ids = (accepted | rejected) - known_ids
            if unknown_ids:
                raise ValueError(
                    f"change ids do not belong to this draft: {sorted(unknown_ids)}"
                )
            for change_id in accepted:
                connection.execute(
                    "UPDATE pending_story_changes SET status = 'accepted', updated_at = ? "
                    "WHERE id = ?",
                    (timestamp, change_id),
                )
            for change_id in rejected:
                connection.execute(
                    "UPDATE pending_story_changes SET status = 'rejected', updated_at = ? "
                    "WHERE id = ?",
                    (timestamp, change_id),
                )
            undecided = connection.execute(
                "SELECT id FROM pending_story_changes WHERE draft_id = ? AND status = 'pending'",
                (draft["id"],),
            ).fetchall()
            if undecided:
                raise ValueError(
                    "every pending canon change must be explicitly accepted or rejected; "
                    f"undecided ids: {[int(row['id']) for row in undecided]}"
                )
            if connection.execute(
                "SELECT 1 FROM chapters WHERE number = ?",
                (draft["chapter_number"],),
            ).fetchone():
                raise ValueError(
                    f"canonical chapter {draft['chapter_number']} already exists"
                )
            self._set_revision_suppressed(connection, True)
            version_id = self._create_canonical_version(
                connection, int(draft["chapter_number"]), timestamp
            )
            cursor = connection.execute(
                """INSERT INTO chapters
                   (number, title, content, summary, created_at, updated_at)
                   VALUES (?, ?, ?, ?, ?, ?)""",
                (
                    draft["chapter_number"],
                    draft["title"],
                    draft["content"],
                    draft["summary_so_far"],
                    timestamp,
                    timestamp,
                ),
            )
            chapter_id = int(cursor.lastrowid)

            accepted_rows = [row for row in rows if int(row["id"]) in accepted]
            priority = {
                "new_character": 0,
                "character_fact": 1,
                "relationship": 2,
                "lore": 3,
                "event": 4,
            }
            accepted_rows.sort(key=lambda row: (priority[str(row["change_type"])], row["id"]))
            canon_delta: dict[str, list[dict[str, object]]] = {
                "events": [],
                "character_facts": [],
                "relationship_changes": [],
                "lore_changes": [],
                "new_characters": [],
                "other_changes": [],
            }
            for row in accepted_rows:
                change_type = str(row["change_type"])
                payload = json.loads(row["payload_json"])
                relationship_action = None
                if change_type == "relationship":
                    relationship_action = self._relationship_action(
                        connection, payload
                    )
                created = self._apply_change(
                    connection, change_type, payload, chapter_id, timestamp
                )
                if created:
                    applied_counts[change_type] += 1
                    self._append_canon_delta(
                        canon_delta,
                        change_type,
                        payload,
                        relationship_action=relationship_action,
                    )
                else:
                    skipped_counts[change_type] += 1

            canon_revision = self._advance_canon_revision(connection)
            self._set_revision_suppressed(connection, False)
            summary = self._bounded_text(
                str(draft["summary_so_far"]), MAX_COMMIT_SUMMARY_CHARACTERS
            )
            metadata = connection.execute(
                "SELECT title FROM story_metadata WHERE id = 1"
            ).fetchone()
            story_title = str(metadata["title"]) if metadata is not None else None
            delta_json = json.dumps(
                canon_delta,
                ensure_ascii=False,
                sort_keys=True,
                separators=(",", ":"),
            )
            commit_cursor = connection.execute(
                """INSERT INTO canon_commits
                   (version_id, canon_revision, story_title, chapter_number,
                    chapter_summary, delta_json, created_at, active)
                   VALUES (?, ?, ?, ?, ?, ?, ?, 1)""",
                (
                    version_id,
                    canon_revision,
                    story_title,
                    draft["chapter_number"],
                    summary,
                    delta_json,
                    timestamp,
                ),
            )
            commit_id = int(commit_cursor.lastrowid)

            connection.execute(
                """UPDATE draft_chapters
                   SET status = 'committed', canonical_chapter_id = ?,
                       committed_at = ?, updated_at = ?
                   WHERE id = ?""",
                (chapter_id, timestamp, timestamp, draft["id"]),
            )
            chapter = connection.execute(
                "SELECT * FROM chapters WHERE id = ?", (chapter_id,)
            ).fetchone()
            final_draft = connection.execute(
                "SELECT * FROM draft_chapters WHERE id = ?", (draft["id"],)
            ).fetchone()

        return {
            "ok": True,
            "chapter": {
                "id": int(chapter["id"]),
                "number": int(chapter["number"]),
                "title": str(chapter["title"]),
                "content_characters": len(str(chapter["content"])),
            },
            "applied_change_counts": applied_counts,
            "skipped_existing_counts": skipped_counts,
            "accepted_change_ids": sorted(accepted),
            "rejected_change_ids": sorted(rejected),
            "draft_status": str(final_draft["status"]),
            "canonical_version_id": version_id,
            "commit_id": commit_id,
            "canon_revision": canon_revision,
            "story_identifier": {"story_title": story_title},
            "chapter_number": int(chapter["number"]),
            "chapter_summary": summary,
            "canon_delta": canon_delta,
            "committed_at": timestamp,
            "semantic_index": "rebuild_required",
        }

    def get_recent_canon_changes(self, count: int = 3) -> dict[str, object]:
        if count <= 0 or count > MAX_RECENT_CANON_CHANGES:
            raise ValueError(
                f"count must be between 1 and {MAX_RECENT_CANON_CHANGES}"
            )
        with self.database.connect() as connection:
            revision = int(
                connection.execute(
                    "SELECT revision FROM canon_state WHERE id = 1"
                ).fetchone()["revision"]
            )
            rows = connection.execute(
                """SELECT id, version_id, canon_revision, story_title,
                          chapter_number, chapter_summary, delta_json, created_at
                   FROM canon_commits
                   WHERE active = 1
                   ORDER BY canon_revision DESC, id DESC
                   LIMIT ?""",
                (count,),
            ).fetchall()
        return {
            "ok": True,
            "canon_revision": revision,
            "changes": [self._canon_commit_payload(row) for row in rows],
            "count": len(rows),
            "maximum_count": MAX_RECENT_CANON_CHANGES,
        }

    def get_story_versions(self, limit: int = 10) -> dict[str, object]:
        if limit <= 0 or limit > MAX_VERSION_RESULTS:
            raise ValueError(f"limit must be between 1 and {MAX_VERSION_RESULTS}")
        with self.database.connect() as connection:
            rows = connection.execute(
                """SELECT id, operation, chapter_number, created_at, restored_at
                   FROM canonical_versions ORDER BY id DESC LIMIT ?""",
                (limit,),
            ).fetchall()
        return {
            "ok": True,
            "versions": [
                {
                    "version_id": int(row["id"]),
                    "operation": str(row["operation"]),
                    "chapter_number": int(row["chapter_number"]),
                    "created_at": str(row["created_at"]),
                    "restored": row["restored_at"] is not None,
                    "restored_at": str(row["restored_at"]) if row["restored_at"] else None,
                }
                for row in rows
            ],
        }

    def undo_last_commit(self, expected_version_id: int) -> dict[str, object]:
        if expected_version_id <= 0:
            raise ValueError("expected_version_id must be greater than zero")
        restored_at = _serialize(_now())
        with self.database.connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            row = connection.execute(
                """SELECT * FROM canonical_versions
                   WHERE restored_at IS NULL ORDER BY id DESC LIMIT 1"""
            ).fetchone()
            if row is None:
                raise ValueError("there is no canonical chapter commit to undo")
            actual_version_id = int(row["id"])
            if actual_version_id != expected_version_id:
                raise ValueError(
                    "canonical version conflict: expected latest version "
                    f"{expected_version_id}, current latest version is {actual_version_id}"
                )
            self._set_revision_suppressed(connection, True)
            snapshot = json.loads(str(row["snapshot_json"]))
            self._restore_canonical_snapshot(connection, snapshot)
            canon_revision = self._advance_canon_revision(connection)
            self._set_revision_suppressed(connection, False)
            connection.execute(
                "UPDATE canonical_versions SET restored_at = ? WHERE id = ?",
                (restored_at, actual_version_id),
            )
            connection.execute(
                """UPDATE canon_commits
                   SET active = 0, undone_at = ?, undone_by_revision = ?
                   WHERE version_id = ? AND active = 1""",
                (restored_at, canon_revision, actual_version_id),
            )
            # Search data is derived. Removing it guarantees rolled-back text
            # cannot be returned; an explicit rebuild recreates a fresh index.
            connection.execute("DELETE FROM semantic_chunks")
            connection.execute("DELETE FROM semantic_index_state")

        return {
            "ok": True,
            "action": "canonical_commit_undone",
            "version_id": expected_version_id,
            "restored_to": "immediately_before_chapter_commit",
            "undone_chapter_number": int(row["chapter_number"]),
            "semantic_index": "rebuild_required",
            "draft_state_restored": False,
            "canon_revision": canon_revision,
        }

    @staticmethod
    def _set_revision_suppressed(
        connection: sqlite3.Connection, suppressed: bool
    ) -> None:
        connection.execute(
            "UPDATE canon_revision_control SET suppressed = ? WHERE id = 1",
            (1 if suppressed else 0,),
        )

    @staticmethod
    def _advance_canon_revision(connection: sqlite3.Connection) -> int:
        connection.execute(
            "UPDATE canon_state SET revision = revision + 1 WHERE id = 1"
        )
        row = connection.execute(
            "SELECT revision FROM canon_state WHERE id = 1"
        ).fetchone()
        return int(row["revision"])

    @staticmethod
    def _bounded_text(value: object, maximum: int) -> str:
        text = str(value).strip()
        return text if len(text) <= maximum else text[:maximum]

    def _relationship_action(
        self, connection: sqlite3.Connection, payload: dict[str, object]
    ) -> str:
        first = self._require_character(connection, str(payload["character_a"]))
        second = self._require_character(connection, str(payload["character_b"]))
        row = connection.execute(
            """SELECT 1 FROM relationships
               WHERE (source_character_id = ? AND target_character_id = ?)
                  OR (source_character_id = ? AND target_character_id = ?)
               LIMIT 1""",
            (first["id"], second["id"], second["id"], first["id"]),
        ).fetchone()
        return "updated" if row is not None else "created"

    def _append_canon_delta(
        self,
        delta: dict[str, list[dict[str, object]]],
        change_type: str,
        payload: dict[str, object],
        *,
        relationship_action: str | None = None,
    ) -> None:
        bounded = lambda value: self._bounded_text(value, MAX_DELTA_TEXT_CHARACTERS)
        if change_type == "event":
            delta["events"].append(
                {
                    "description": bounded(payload["description"]),
                    "event_at": str(payload["event_at"]),
                    "character": payload.get("character_name"),
                }
            )
        elif change_type == "character_fact":
            delta["character_facts"].append(
                {
                    "character": bounded(payload["character"]),
                    "fact": bounded(payload["fact"]),
                }
            )
        elif change_type == "relationship":
            delta["relationship_changes"].append(
                {
                    "character_a": bounded(payload["character_a"]),
                    "character_b": bounded(payload["character_b"]),
                    "relationship_type": bounded(payload["relationship_type"]),
                    "description": bounded(payload.get("description", "")),
                    "action": relationship_action or "changed",
                }
            )
        elif change_type == "lore":
            delta["lore_changes"].append(
                {
                    "topic": bounded(payload["topic"]),
                    "content": bounded(payload["content"]),
                }
            )
        elif change_type == "new_character":
            delta["new_characters"].append(
                {
                    "name": bounded(payload["name"]),
                    "description": bounded(payload.get("description", "")),
                }
            )

    @staticmethod
    def _canon_commit_payload(row: sqlite3.Row) -> dict[str, object]:
        return {
            "commit_id": int(row["id"]),
            "canonical_version_id": int(row["version_id"]),
            "canon_revision": int(row["canon_revision"]),
            "story_identifier": {"story_title": row["story_title"]},
            "chapter_number": int(row["chapter_number"]),
            "chapter_summary": str(row["chapter_summary"]),
            "canon_delta": json.loads(str(row["delta_json"])),
            "committed_at": str(row["created_at"]),
        }

    @staticmethod
    def _create_canonical_version(
        connection: sqlite3.Connection, chapter_number: int, timestamp: str
    ) -> int:
        tables: dict[str, list[dict[str, object]]] = {}
        for table, columns in CANONICAL_TABLE_COLUMNS.items():
            selected = ", ".join(columns)
            rows = connection.execute(
                f"SELECT {selected} FROM {table} ORDER BY id"
            ).fetchall()
            tables[table] = [dict(row) for row in rows]
        snapshot_json = json.dumps(
            {"schema_version": 1, "tables": tables},
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        )
        cursor = connection.execute(
            """INSERT INTO canonical_versions
               (operation, chapter_number, snapshot_json, created_at)
               VALUES ('chapter_commit', ?, ?, ?)""",
            (chapter_number, snapshot_json, timestamp),
        )
        return int(cursor.lastrowid)

    @staticmethod
    def _restore_canonical_snapshot(
        connection: sqlite3.Connection, snapshot: object
    ) -> None:
        if not isinstance(snapshot, dict) or snapshot.get("schema_version") != 1:
            raise ValueError("canonical version snapshot is invalid")
        tables = snapshot.get("tables")
        if not isinstance(tables, dict) or set(tables) != set(CANONICAL_TABLE_COLUMNS):
            raise ValueError("canonical version snapshot is incomplete")

        draft_links = connection.execute(
            "SELECT id, canonical_chapter_id FROM draft_chapters "
            "WHERE canonical_chapter_id IS NOT NULL"
        ).fetchall()
        connection.execute(
            "UPDATE draft_chapters SET canonical_chapter_id = NULL "
            "WHERE canonical_chapter_id IS NOT NULL"
        )
        for table in (
            "story_events", "character_facts", "relationships", "lore_entries",
            "chapters", "characters", "story_metadata",
        ):
            connection.execute(f"DELETE FROM {table}")

        for table in (
            "story_metadata", "characters", "chapters", "character_facts",
            "relationships", "lore_entries", "story_events",
        ):
            columns = CANONICAL_TABLE_COLUMNS[table]
            rows = tables[table]
            if not isinstance(rows, list):
                raise ValueError("canonical version snapshot table is invalid")
            placeholders = ", ".join("?" for _ in columns)
            column_sql = ", ".join(columns)
            for item in rows:
                if not isinstance(item, dict) or set(item) != set(columns):
                    raise ValueError("canonical version snapshot row is invalid")
                connection.execute(
                    f"INSERT INTO {table} ({column_sql}) VALUES ({placeholders})",
                    tuple(item[column] for column in columns),
                )

        restored_chapter_ids = {
            int(item["id"]) for item in tables["chapters"]
        }
        for link in draft_links:
            chapter_id = int(link["canonical_chapter_id"])
            if chapter_id in restored_chapter_ids:
                connection.execute(
                    "UPDATE draft_chapters SET canonical_chapter_id = ? WHERE id = ?",
                    (chapter_id, link["id"]),
                )

    def _apply_change(
        self,
        connection: sqlite3.Connection,
        change_type: str,
        payload: dict[str, object],
        chapter_id: int,
        timestamp: str,
    ) -> bool:
        if change_type == "new_character":
            name = _required(str(payload["name"]), "name")
            description = str(payload.get("description", "")).strip()
            row = self._character_by_name(connection, name)
            if row is not None:
                if str(row["description"]) != description:
                    raise ValueError(
                        f"character '{name}' already exists with a different description"
                    )
                return False
            connection.execute(
                "INSERT INTO characters (name, description, created_at) VALUES (?, ?, ?)",
                (name, description, timestamp),
            )
            return True

        if change_type == "character_fact":
            character = self._require_character(connection, str(payload["character"]))
            fact = _required(str(payload["fact"]), "fact")
            rows = connection.execute(
                "SELECT fact FROM character_facts WHERE character_id = ?",
                (character["id"],),
            ).fetchall()
            if any(str(row["fact"]).strip().casefold() == fact.casefold() for row in rows):
                return False
            connection.execute(
                "INSERT INTO character_facts (character_id, fact, created_at) VALUES (?, ?, ?)",
                (character["id"], fact, timestamp),
            )
            return True

        if change_type == "relationship":
            first = self._require_character(connection, str(payload["character_a"]))
            second = self._require_character(connection, str(payload["character_b"]))
            if first["id"] == second["id"]:
                raise ValueError("relationship characters must be different")
            relationship_type = _required(
                str(payload["relationship_type"]), "relationship_type"
            )
            description = str(payload.get("description", "")).strip()
            row = connection.execute(
                """SELECT * FROM relationships
                   WHERE (source_character_id = ? AND target_character_id = ?)
                      OR (source_character_id = ? AND target_character_id = ?)
                   ORDER BY id LIMIT 1""",
                (first["id"], second["id"], second["id"], first["id"]),
            ).fetchone()
            if row is not None:
                if (
                    str(row["relationship_type"]).casefold() == relationship_type.casefold()
                    and str(row["description"]).strip().casefold() == description.casefold()
                ):
                    return False
                connection.execute(
                    """UPDATE relationships
                       SET relationship_type = ?, description = ?, updated_at = ?
                       WHERE id = ?""",
                    (relationship_type, description, timestamp, row["id"]),
                )
                return True
            connection.execute(
                """INSERT INTO relationships
                   (source_character_id, target_character_id, relationship_type,
                    description, created_at, updated_at)
                   VALUES (?, ?, ?, ?, ?, ?)""",
                (
                    first["id"],
                    second["id"],
                    relationship_type,
                    description,
                    timestamp,
                    timestamp,
                ),
            )
            return True

        if change_type == "lore":
            topic = _required(str(payload["topic"]), "topic")
            content = _required(str(payload["content"]), "content")
            rows = connection.execute(
                "SELECT title, content FROM lore_entries WHERE title = ? COLLATE NOCASE",
                (topic,),
            ).fetchall()
            if any(
                str(row["content"]).strip().casefold() == content.casefold()
                for row in rows
            ):
                return False
            connection.execute(
                "INSERT INTO lore_entries (title, content, created_at, updated_at) "
                "VALUES (?, ?, ?, ?)",
                (topic, content, timestamp, timestamp),
            )
            return True

        if change_type == "event":
            description = _required(str(payload["description"]), "description")
            event_at = _serialize(datetime.fromisoformat(str(payload["event_at"])))
            character_name = payload.get("character_name")
            character_id = None
            if character_name:
                character_id = int(
                    self._require_character(connection, str(character_name))["id"]
                )
            row = connection.execute(
                """SELECT 1 FROM story_events
                   WHERE description = ? COLLATE NOCASE AND event_at = ?
                     AND chapter_id = ? AND character_id IS ? LIMIT 1""",
                (description, event_at, chapter_id, character_id),
            ).fetchone()
            if row is not None:
                return False
            connection.execute(
                """INSERT INTO story_events
                   (description, event_at, chapter_id, character_id, created_at)
                   VALUES (?, ?, ?, ?, ?)""",
                (description, event_at, chapter_id, character_id, timestamp),
            )
            return True

        raise ValueError(f"unsupported pending change type: {change_type}")

    @staticmethod
    def _active_draft_row(connection: sqlite3.Connection) -> sqlite3.Row | None:
        return connection.execute(
            """SELECT * FROM draft_chapters
               WHERE status IN ('in_progress', 'ready_for_commit')
               ORDER BY id DESC LIMIT 1"""
        ).fetchone()

    @staticmethod
    def _start_draft(
        connection: sqlite3.Connection, chapter_number: int, title: str,
        content: str, summary: str, timestamp: str,
    ) -> int:
        """Restart an archived slot only when its chapter is not canonical.

        Revisions continue increasing so a read of the previous draft cannot
        overwrite the new one. Old proposals need a fresh explicit review.
        """
        if connection.execute(
            "SELECT 1 FROM chapters WHERE number = ?", (chapter_number,)
        ).fetchone():
            raise ValueError(f"canonical chapter {chapter_number} already exists")
        prior_draft = connection.execute(
            "SELECT id, status FROM draft_chapters WHERE chapter_number = ?",
            (chapter_number,),
        ).fetchone()
        if prior_draft is not None:
            if prior_draft["status"] not in ("discarded", "committed"):
                raise ValueError(f"chapter {chapter_number} already has an active draft")
            connection.execute("DELETE FROM pending_story_changes WHERE draft_id = ?", (prior_draft["id"],))
            connection.execute(
                """UPDATE draft_chapters SET title=?, content=?, summary_so_far=?,
                   revision=revision+1, status='in_progress', canonical_chapter_id=NULL,
                   committed_at=NULL, created_at=?, updated_at=? WHERE id=?""",
                (title, content, summary, timestamp, timestamp, prior_draft["id"]),
            )
            return int(prior_draft["id"])
        cursor = connection.execute(
            """INSERT INTO draft_chapters
               (chapter_number, title, content, summary_so_far, status, created_at, updated_at)
               VALUES (?, ?, ?, ?, 'in_progress', ?, ?)""",
            (chapter_number, title, content, summary, timestamp, timestamp),
        )
        return int(cursor.lastrowid)

    @staticmethod
    def _require_editable_draft(row: sqlite3.Row, chapter_number: int) -> None:
        if int(row["chapter_number"]) != chapter_number:
            raise ValueError(
                f"chapter {row['chapter_number']} already has the active draft"
            )
        if row["status"] != "in_progress":
            raise ValueError("a ready-for-commit draft can no longer be edited")

    @staticmethod
    def _character_by_name(
        connection: sqlite3.Connection, name: str
    ) -> sqlite3.Row | None:
        return connection.execute(
            "SELECT * FROM characters WHERE name = ? COLLATE NOCASE ORDER BY id LIMIT 1",
            (name,),
        ).fetchone()

    def _require_character(
        self, connection: sqlite3.Connection, name: str
    ) -> sqlite3.Row:
        row = self._character_by_name(connection, _required(name, "character"))
        if row is None:
            raise ValueError(f"character '{name}' does not exist")
        return row

    @staticmethod
    def _metadata(row: sqlite3.Row) -> StoryMetadata:
        return StoryMetadata(
            title=row["title"],
            premise=row["premise"],
            genre=row["genre"],
            tone=row["tone"],
            setting_summary=row["setting_summary"],
            created_at=_deserialize(row["created_at"]),
            updated_at=_deserialize(row["updated_at"]),
        )

    @staticmethod
    def _draft(row: sqlite3.Row) -> DraftChapter:
        return DraftChapter(
            id=int(row["id"]),
            chapter_number=int(row["chapter_number"]),
            title=row["title"],
            content=row["content"],
            summary_so_far=row["summary_so_far"],
            revision=int(row["revision"]),
            status=row["status"],
            canonical_chapter_id=row["canonical_chapter_id"],
            created_at=_deserialize(row["created_at"]),
            updated_at=_deserialize(row["updated_at"]),
            committed_at=(
                _deserialize(row["committed_at"]) if row["committed_at"] else None
            ),
        )

    @staticmethod
    def _pending(row: sqlite3.Row) -> PendingStoryChange:
        return PendingStoryChange(
            id=int(row["id"]),
            draft_id=int(row["draft_id"]),
            change_type=row["change_type"],
            payload=json.loads(row["payload_json"]),
            evidence=row["evidence"],
            status=row["status"],
            created_at=_deserialize(row["created_at"]),
            updated_at=_deserialize(row["updated_at"]),
        )

    @staticmethod
    def _pending_payload(change: PendingStoryChange) -> dict[str, object]:
        return {
            "id": change.id,
            "type": change.change_type,
            **change.payload,
            "evidence": change.evidence,
            "status": change.status,
        }
