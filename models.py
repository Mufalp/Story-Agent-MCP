from dataclasses import dataclass
from datetime import datetime


@dataclass(frozen=True, slots=True)
class Character:
    id: int
    name: str
    description: str
    created_at: datetime


@dataclass(frozen=True, slots=True)
class CharacterFact:
    id: int
    character_id: int
    fact: str
    created_at: datetime


@dataclass(frozen=True, slots=True)
class Chapter:
    id: int
    number: int
    title: str
    content: str
    summary: str
    created_at: datetime
    updated_at: datetime


@dataclass(frozen=True, slots=True)
class StoryEvent:
    id: int
    description: str
    event_at: datetime
    chapter_id: int | None
    character_id: int | None
    created_at: datetime


@dataclass(frozen=True, slots=True)
class Relationship:
    id: int
    source_character_id: int
    target_character_id: int
    relationship_type: str
    description: str
    created_at: datetime
    updated_at: datetime


@dataclass(frozen=True, slots=True)
class LoreEntry:
    id: int
    title: str
    content: str
    created_at: datetime
    updated_at: datetime


@dataclass(frozen=True, slots=True)
class StoryMetadata:
    title: str
    premise: str
    genre: str
    tone: str
    setting_summary: str
    created_at: datetime
    updated_at: datetime


@dataclass(frozen=True, slots=True)
class DraftChapter:
    id: int
    chapter_number: int
    title: str
    content: str
    summary_so_far: str
    revision: int
    status: str
    canonical_chapter_id: int | None
    created_at: datetime
    updated_at: datetime
    committed_at: datetime | None


@dataclass(frozen=True, slots=True)
class PendingStoryChange:
    id: int
    draft_id: int
    change_type: str
    payload: dict[str, object]
    evidence: str
    status: str
    created_at: datetime
    updated_at: datetime
