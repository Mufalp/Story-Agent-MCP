import os
import json
import sqlite3
from datetime import datetime
from pathlib import Path
from typing import Annotated
from typing import Literal
from urllib.parse import unquote

from mcp.server.fastmcp import FastMCP
from mcp.types import ToolAnnotations
from pydantic import Field

from database import Database, DatabaseSchemaError
from models import Chapter
from services import (
    ReaderExportService,
    ExportError,
    DiagnosticsService,
    ContinuityService,
    FastEmbedder,
    InitialLoreEntry,
    InitialStoryEvent,
    NewStorySetup,
    ProposalService,
    RetrievalService,
    StoryChangeProposal,
    StoryClaim,
    StoryService,
    StoryInitializationError,
    StoryWorkspaceService,
    PendingChange,
    ProjectRegistry,
    ProjectRegistryError,
)
from services.retrieval_service import MAX_RESULTS as MAX_SEMANTIC_RESULTS


PROJECT_ROOT = Path(__file__).resolve().parent
DEFAULT_DATABASE = PROJECT_ROOT / "data" / "story_agent.db"
DEFAULT_PROJECTS_DIRECTORY = PROJECT_ROOT / "data" / "projects"

MAX_SCENE_CHARACTERS = 4
MAX_SCENE_FACTS_PER_CHARACTER = 6
MAX_SCENE_RECENT_CHAPTERS = 3
MAX_SCENE_TIMELINE_EVENTS = 12
MAX_SCENE_LORE_QUERIES = 3
MAX_SCENE_LORE_MATCHES = 3
MAX_NAME_CHARACTERS = 100
MAX_QUERY_CHARACTERS = 200
MAX_DESCRIPTION_CHARACTERS = 600
MAX_FACT_CHARACTERS = 300
MAX_RELATIONSHIP_DESCRIPTION_CHARACTERS = 500
MAX_CHAPTER_EXCERPT_CHARACTERS = 1200
MAX_EVENT_DESCRIPTION_CHARACTERS = 400
MAX_LORE_EXCERPT_CHARACTERS = 700
MAX_CHAPTER_TITLE_CHARACTERS = 200
MAX_CHAPTER_CONTENT_CHARACTERS = 100_000
MAX_CHAPTER_SUMMARY_CHARACTERS = 2_000
MAX_WRITE_EVENT_DESCRIPTION_CHARACTERS = 1_000
MAX_WRITE_FACT_CHARACTERS = 1_000
MAX_RELATIONSHIP_TYPE_CHARACTERS = 100
MAX_WRITE_RELATIONSHIP_DESCRIPTION_CHARACTERS = 2_000
MAX_LORE_TOPIC_CHARACTERS = 200
MAX_LORE_CONTENT_CHARACTERS = 20_000
MAX_RESOURCE_CHARACTERS = 100
MAX_RESOURCE_FACTS = 50
MAX_RESOURCE_TIMELINE_EVENTS = 50
MAX_RESOURCE_SUMMARY_EVENTS = 10
MAX_RESOURCE_CHAPTER_CONTENT_CHARACTERS = 8_000
MAX_RESOURCE_DESCRIPTION_CHARACTERS = 1_000
MAX_RESOURCE_FACT_CHARACTERS = 500
MAX_RESOURCE_OVERVIEW_CHARACTERS = 600

SceneCharacterName = Annotated[
    str, Field(min_length=1, max_length=MAX_NAME_CHARACTERS)
]
SceneCharacters = Annotated[
    list[SceneCharacterName],
    Field(min_length=1, max_length=MAX_SCENE_CHARACTERS),
]
SceneChapterNumber = Annotated[int, Field(gt=0)]
SceneRecentChapterCount = Annotated[
    int, Field(ge=0, le=MAX_SCENE_RECENT_CHAPTERS)
]
SceneLoreQuery = Annotated[
    str, Field(min_length=1, max_length=MAX_QUERY_CHARACTERS)
]
SceneLoreQueries = Annotated[
    list[SceneLoreQuery], Field(max_length=MAX_SCENE_LORE_QUERIES)
]
SemanticSourceType = Literal["chapter", "lore", "event", "character_fact"]
SemanticSourceTypes = Annotated[
    list[SemanticSourceType], Field(min_length=1, max_length=4)
]
SemanticResultLimit = Annotated[int, Field(ge=1, le=MAX_SEMANTIC_RESULTS)]
PromptChapterNumber = Annotated[
    str,
    Field(
        min_length=1,
        max_length=20,
        description="Positive chapter number the client intends to work on",
    ),
]
PromptBrief = Annotated[
    str,
    Field(
        min_length=1,
        max_length=5_000,
        description="User's goals, constraints, or scene brief",
    ),
]
PromptCharacters = Annotated[
    str,
    Field(
        max_length=1_000,
        description="Optional comma-separated focus characters",
    ),
]
PromptDraft = Annotated[
    str,
    Field(
        min_length=1,
        max_length=100_000,
        description="Draft text to check without modifying or saving it",
    ),
]
PromptSourceText = Annotated[
    str,
    Field(
        min_length=1,
        max_length=100_000,
        description="Source scene or chapter supporting the proposed changes",
    ),
]
PromptProposal = Annotated[
    str,
    Field(
        min_length=1,
        max_length=50_000,
        description="Structured story-change proposal to review",
    ),
]
DraftChapterNumber = Annotated[int, Field(gt=0)]
DraftTitle = Annotated[str, Field(min_length=1, max_length=200)]
DraftContent = Annotated[str, Field(max_length=2_000_000)]
DraftChunk = Annotated[str, Field(min_length=1, max_length=50_000)]
DraftSummary = Annotated[str, Field(max_length=5_000)]
DraftSegmentStart = Annotated[int, Field(ge=0)]
DraftSegmentSize = Annotated[int, Field(ge=1, le=8_000)]
DraftChangeIds = Annotated[list[int], Field(max_length=100)]
DraftRevision = Annotated[int, Field(gt=0)]
VersionId = Annotated[int, Field(gt=0)]
VersionLimit = Annotated[int, Field(ge=1, le=50)]
RecentCanonChangeCount = Annotated[int, Field(ge=1, le=20)]
SetupTitle = Annotated[str, Field(min_length=1, max_length=200)]
SetupPremise = Annotated[str, Field(min_length=1, max_length=5_000)]
SetupShortText = Annotated[str, Field(min_length=1, max_length=200)]
SetupSetting = Annotated[str, Field(min_length=1, max_length=5_000)]
SetupCharacterName = Annotated[str, Field(min_length=1, max_length=100)]
SetupCharacterDescription = Annotated[str, Field(max_length=600)]
SetupFact = Annotated[str, Field(min_length=1, max_length=1_000)]
SetupFacts = Annotated[list[SetupFact], Field(max_length=20)]
SetupLore = Annotated[list[InitialLoreEntry], Field(max_length=20)]
ProjectDisplayName = Annotated[str, Field(min_length=1, max_length=100)]
ProjectConfirmationName = Annotated[str, Field(min_length=1, max_length=100)]
ProjectId = Annotated[
    str,
    Field(
        pattern=r"^story_[0-9a-f]{24}$",
        description="Generated registered project ID; never a filesystem path",
    ),
]

server = FastMCP(
    "story-agent",
    instructions=(
        "Controlled access to canonical story data. Use read tools before "
        "guessing about characters, chapters, chronology, lore, or relationships. "
        "Use write tools only to persist story changes the user has accepted; "
        "never infer and persist every detail automatically. Prefer "
        "get_scene_context when a scene needs several kinds of context. "
        "Use semantic_search_story to locate potentially relevant unstructured "
        "passages, but verify structured facts with canonical read tools. "
        "After drafting, Codex should extract bounded structured claims and call "
        "validate_story_claims before commit_draft, then author the continuity "
        "report itself. Unknown results are not contradictions. After "
        "writing a scene, Codex may author a bounded change proposal and pass it "
        "to validate_story_change_proposal; review that read-only result before "
        "saving proposals. Autosave every generated chapter chunk with "
        "append_to_draft. Draft saves never change canon. Only call commit_draft "
        "after the user explicitly finishes the chapter, continuity has been "
        "reviewed, and every pending change is accepted or rejected. When a "
        "user asks to create a story, collect any missing project display name "
        "and required setup fields in one compact conversational question; never "
        "invent the display name or required story details. Once the user supplies "
        "the name, call create_story_project; that explicit call selects the new "
        "empty project. Then call initialize_story when all required setup fields "
        "are available. To switch stories, list projects if "
        "needed and explicitly call select_story_project with its registered ID. "
        "Draft rewrites must be user-initiated and use replace_current_draft "
        "with the revision returned by get_current_draft. Before project deletion, "
        "resolve the exact registered project and obtain explicit confirmation. "
        "Before canonical undo, call get_story_versions and pass the latest version "
        "ID to undo_last_commit only after explicit user intent. At a new session "
        "or when recent committed changes matter, call get_recent_canon_changes. "
        "Do not invent "
        "required details or require the CLI for normal setup."
    ),
)

WRITE_ANNOTATIONS = ToolAnnotations(
    readOnlyHint=False,
    destructiveHint=False,
    idempotentHint=True,
    openWorldHint=False,
)
READ_ONLY_ANNOTATIONS = ToolAnnotations(
    readOnlyHint=True,
    destructiveHint=False,
    idempotentHint=True,
    openWorldHint=False,
)
DESTRUCTIVE_ANNOTATIONS = ToolAnnotations(
    readOnlyHint=False,
    destructiveHint=True,
    idempotentHint=False,
    openWorldHint=False,
)


def _database_path() -> Path:
    projects_directory = _projects_directory()
    if os.getenv("STORY_AGENT_PROJECTS_DIR") or (
        projects_directory / "project_registry.db"
    ).exists():
        selected = ProjectRegistry(projects_directory).current_database_path()
        if selected is not None:
            return selected
    configured = os.getenv("STORY_AGENT_DATABASE")
    return Path(configured).expanduser() if configured else DEFAULT_DATABASE


def _projects_directory() -> Path:
    configured = os.getenv("STORY_AGENT_PROJECTS_DIR")
    return (
        Path(configured).expanduser()
        if configured
        else DEFAULT_PROJECTS_DIRECTORY
    )


def _project_registry() -> ProjectRegistry:
    return ProjectRegistry(_projects_directory())


def _project_error(exc: ProjectRegistryError) -> dict[str, object]:
    return _write_error(exc.code, str(exc))


def list_story_projects_result(registry: ProjectRegistry) -> dict[str, object]:
    return {"ok": True, **registry.list_projects()}


def create_story_project_result(
    registry: ProjectRegistry, display_name: str
) -> dict[str, object]:
    try:
        project = registry.create_project(display_name)
    except ProjectRegistryError as exc:
        return _project_error(exc)
    except (OSError, sqlite3.DatabaseError):
        return _write_error(
            "project_creation_failed",
            "The story project could not be created; no project was registered.",
        )
    return {"ok": True, "project": project}


def select_story_project_result(
    registry: ProjectRegistry, project_id: str
) -> dict[str, object]:
    try:
        project = registry.select_project(project_id)
    except ProjectRegistryError as exc:
        return _project_error(exc)
    return {"ok": True, "project": project}


def get_current_story_project_result(
    registry: ProjectRegistry,
) -> dict[str, object]:
    try:
        current = registry.current_project()
    except ProjectRegistryError as exc:
        return _project_error(exc)
    return {"ok": True, **current}


def delete_story_project_result(
    registry: ProjectRegistry,
    project_id: str,
    confirmation_name: str,
    delete_selected: bool = False,
) -> dict[str, object]:
    try:
        deleted = registry.delete_project(
            project_id,
            confirmation_name,
            delete_selected=delete_selected,
        )
    except ProjectRegistryError as exc:
        return _project_error(exc)
    except OSError:
        return _write_error(
            "project_deletion_failed",
            "The story project could not be deleted safely.",
        )
    return {"ok": True, "project": deleted}


def get_character_result(
    story_service: StoryService, name: str
) -> dict[str, object]:
    """Build the structured result independently of the MCP transport."""
    character = story_service.get_character_by_name(name)
    if character is None:
        return {
            "found": False,
            "name": None,
            "description": None,
            "facts": [],
        }

    facts = story_service.list_character_facts(character.id)
    return {
        "found": True,
        "name": character.name,
        "description": character.description,
        "facts": [fact.fact for fact in facts],
    }


def create_character_result(
    story_service: StoryService, name: str, description: str = ""
) -> dict[str, object]:
    cleaned_name, error = _write_text(name, "name", MAX_NAME_CHARACTERS)
    if error:
        return error
    cleaned_description, error = _write_text(
        description,
        "description",
        MAX_DESCRIPTION_CHARACTERS,
        allow_empty=True,
    )
    if error:
        return error
    try:
        character, created = story_service.create_character_if_new(
            cleaned_name, cleaned_description
        )
    except ValueError as exc:
        return _write_error("character_exists", str(exc), "name")
    return {
        "ok": True,
        "action": "created" if created else "unchanged",
        "character": {
            "name": character.name,
            "description": character.description,
            "created_at": character.created_at.isoformat(),
        },
    }


def validate_story_change_proposal_result(
    story_service: StoryService,
    text: str,
    proposal: StoryChangeProposal,
    chapter_number: int | None = None,
) -> dict[str, object]:
    try:
        return ProposalService(story_service).validate(
            text, proposal, chapter_number
        )
    except ValueError as exc:
        return _write_error("validation_error", str(exc))


def validate_story_claims_result(
    story_service: StoryService, claims: list[StoryClaim]
) -> dict[str, object]:
    """Validate already-extracted claims independently of the MCP transport."""
    try:
        return ContinuityService(story_service).validate(claims)
    except ValueError as exc:
        return _write_error("validation_error", str(exc))


def semantic_search_story_result(
    story_service: StoryService,
    query: str,
    limit: int = 5,
    source_types: list[str] | None = None,
) -> dict[str, object]:
    """Build bounded semantic results independently of the MCP transport."""
    try:
        return RetrievalService(story_service, FastEmbedder()).search(
            query, limit, source_types
        )
    except ValueError as exc:
        return _write_error("validation_error", str(exc))
    except RuntimeError as exc:
        return _write_error("search_unavailable", str(exc))


def _draft_payload(draft: object) -> dict[str, object]:
    return {
        "id": draft.id,
        "chapter_number": draft.chapter_number,
        "title": draft.title,
        "status": draft.status,
        "content_characters": len(draft.content),
        "summary_so_far": draft.summary_so_far,
        "revision": draft.revision,
        "updated_at": draft.updated_at.isoformat(),
    }


def get_story_status_result(story_service: StoryService) -> dict[str, object]:
    return StoryWorkspaceService(story_service).status()


def initialize_story_result(
    story_service: StoryService, setup: NewStorySetup
) -> dict[str, object]:
    """Initialize through the shared domain transaction, independent of transport."""
    try:
        result = StoryWorkspaceService(story_service).initialize_story(setup)
    except StoryInitializationError as exc:
        return _write_error(exc.code, str(exc))
    except sqlite3.DatabaseError:
        return _write_error(
            "story_initialization_failed",
            "Story initialization failed; no changes were saved.",
        )

    metadata = result["story"]
    return {
        "ok": True,
        "story": {
            "title": metadata.title,
            "premise": metadata.premise,
            "genre": metadata.genre,
            "tone": metadata.tone,
            "setting_summary": metadata.setting_summary,
            "created_at": metadata.created_at.isoformat(),
        },
        "main_character": {
            "name": setup.main_character_name,
            "description": setup.main_character_description,
        },
        "created": {
            "character_facts": result["initial_fact_count"],
            "lore_entries": result["initial_lore_count"],
            "opening_event": result["opening_event_created"],
        },
        "canon_revision": result["canon_revision"],
    }


def get_current_draft_result(story_service: StoryService) -> dict[str, object]:
    return StoryWorkspaceService(story_service).get_current_draft_context()


def get_draft_segment_result(
    story_service: StoryService, start: int = 0, max_characters: int = 4_000
) -> dict[str, object]:
    try:
        return StoryWorkspaceService(story_service).get_draft_segment(
            start, max_characters
        )
    except ValueError as exc:
        return _write_error("validation_error", str(exc))


def save_draft_result(
    story_service: StoryService,
    chapter_number: int,
    title: str,
    content: str,
    summary_so_far: str = "",
) -> dict[str, object]:
    try:
        draft = StoryWorkspaceService(story_service).save_draft(
            chapter_number, title, content, summary_so_far
        )
    except ValueError as exc:
        return _write_error("draft_not_saved", str(exc))
    return {"ok": True, "action": "autosaved", "draft": _draft_payload(draft)}


def append_to_draft_result(
    story_service: StoryService,
    chapter_number: int,
    title: str,
    content_chunk: str,
    summary_so_far: str | None = None,
) -> dict[str, object]:
    try:
        draft = StoryWorkspaceService(story_service).append_to_draft(
            chapter_number, title, content_chunk, summary_so_far
        )
    except ValueError as exc:
        return _write_error("draft_not_saved", str(exc))
    return {"ok": True, "action": "autosaved", "draft": _draft_payload(draft)}


def replace_current_draft_result(
    story_service: StoryService,
    content: str,
    expected_draft_revision: int,
    summary_so_far: str | None = None,
) -> dict[str, object]:
    workspace = StoryWorkspaceService(story_service)
    try:
        draft = workspace.replace_current_draft(
            content, expected_draft_revision, summary_so_far
        )
    except ValueError as exc:
        code = (
            "draft_revision_conflict"
            if "draft revision conflict" in str(exc)
            else "draft_not_replaced"
        )
        return _write_error(code, str(exc))
    return {
        "ok": True,
        "action": "draft_replaced",
        "canon_changed": False,
        "draft": _draft_payload(draft),
        "pending_changes_require_review": bool(
            workspace.list_pending_changes(draft.id)
        ),
    }


def save_pending_draft_changes_result(
    story_service: StoryService, changes: list[PendingChange]
) -> dict[str, object]:
    try:
        return StoryWorkspaceService(story_service).save_pending_changes(changes)
    except ValueError as exc:
        return _write_error("pending_changes_not_saved", str(exc))


def mark_draft_ready_result(story_service: StoryService) -> dict[str, object]:
    try:
        draft = StoryWorkspaceService(story_service).mark_draft_ready()
    except ValueError as exc:
        return _write_error("draft_not_ready", str(exc))
    return {"ok": True, "draft": _draft_payload(draft)}


def commit_draft_result(
    story_service: StoryService,
    accepted_change_ids: list[int],
    rejected_change_ids: list[int],
    continuity_reviewed: bool,
) -> dict[str, object]:
    try:
        return StoryWorkspaceService(story_service).commit_current_draft(
            accepted_change_ids,
            rejected_change_ids,
            continuity_reviewed=continuity_reviewed,
        )
    except (ValueError, sqlite3.IntegrityError) as exc:
        return _write_error("draft_not_committed", str(exc))


def get_story_versions_result(
    story_service: StoryService, limit: int = 10
) -> dict[str, object]:
    try:
        return StoryWorkspaceService(story_service).get_story_versions(limit)
    except ValueError as exc:
        return _write_error("validation_error", str(exc))


def get_recent_canon_changes_result(
    story_service: StoryService, count: int = 3
) -> dict[str, object]:
    try:
        return StoryWorkspaceService(story_service).get_recent_canon_changes(count)
    except ValueError as exc:
        return _write_error("validation_error", str(exc))


def undo_last_commit_result(
    story_service: StoryService, expected_version_id: int
) -> dict[str, object]:
    try:
        return StoryWorkspaceService(story_service).undo_last_commit(
            expected_version_id
        )
    except (ValueError, sqlite3.DatabaseError) as exc:
        code = (
            "canonical_version_conflict"
            if "canonical version conflict" in str(exc)
            else "canon_not_restored"
        )
        return _write_error(code, str(exc))


def _chapter_payload(chapter: Chapter) -> dict[str, object]:
    return {
        "number": chapter.number,
        "title": chapter.title,
        "content": chapter.content,
        "summary": chapter.summary,
        "created_at": chapter.created_at.isoformat(),
        "updated_at": chapter.updated_at.isoformat(),
    }


def get_chapter_result(
    story_service: StoryService, number: int
) -> dict[str, object]:
    chapter = story_service.get_chapter_by_number(number)
    if chapter is None:
        return {
            "found": False,
            "number": number,
            "title": None,
            "content": None,
            "created_at": None,
            "updated_at": None,
        }
    return {"found": True, **_chapter_payload(chapter)}


def _write_error(
    code: str, message: str, field: str | None = None
) -> dict[str, object]:
    error: dict[str, object] = {"code": code, "message": message}
    if field is not None:
        error["field"] = field
    return {"ok": False, "error": error}


def _write_text(
    value: str,
    field_name: str,
    maximum_length: int,
    *,
    allow_empty: bool = False,
) -> tuple[str | None, dict[str, object] | None]:
    if not isinstance(value, str):
        return None, _write_error(
            "validation_error", f"{field_name} must be a string", field_name
        )
    cleaned = value.strip()
    if not cleaned and not allow_empty:
        return None, _write_error(
            "validation_error", f"{field_name} must not be empty", field_name
        )
    if len(cleaned) > maximum_length:
        return None, _write_error(
            "validation_error",
            f"{field_name} must not exceed {maximum_length} characters",
            field_name,
        )
    return cleaned, None


def save_chapter_result(
    story_service: StoryService,
    number: int,
    title: str,
    content: str,
    summary: str | None = None,
    allow_update: bool = False,
) -> dict[str, object]:
    if isinstance(number, bool) or not isinstance(number, int) or number <= 0:
        return _write_error(
            "validation_error", "number must be greater than zero", "number"
        )
    cleaned_title, error = _write_text(
        title, "title", MAX_CHAPTER_TITLE_CHARACTERS
    )
    if error:
        return error
    _, error = _write_text(
        content, "content", MAX_CHAPTER_CONTENT_CHARACTERS
    )
    if error:
        return error
    if len(content) > MAX_CHAPTER_CONTENT_CHARACTERS:
        return _write_error(
            "validation_error",
            f"content must not exceed {MAX_CHAPTER_CONTENT_CHARACTERS} characters",
            "content",
        )
    cleaned_summary, error = _write_text(
        summary or "",
        "summary",
        MAX_CHAPTER_SUMMARY_CHARACTERS,
        allow_empty=True,
    )
    if error:
        return error

    existing = story_service.get_chapter_by_number(number)
    if existing is not None and not allow_update:
        return _write_error(
            "chapter_exists",
            f"chapter {number} already exists; set allow_update=true to replace it",
            "number",
        )
    try:
        chapter = story_service.save_chapter(
            number,
            cleaned_title,
            content,
            cleaned_summary,
            allow_update=allow_update,
        )
    except ValueError as exc:
        code = "chapter_exists" if "already exists" in str(exc) else "validation_error"
        return _write_error(code, str(exc))
    return {
        "ok": True,
        "action": "updated" if existing is not None else "created",
        "chapter": {
            "number": chapter.number,
            "title": chapter.title,
            "summary": chapter.summary,
            "content_length": len(chapter.content),
            "created_at": chapter.created_at.isoformat(),
            "updated_at": chapter.updated_at.isoformat(),
        },
    }


def add_story_event_result(
    story_service: StoryService,
    description: str,
    event_at: str,
    chapter_number: int | None = None,
    character_name: str | None = None,
) -> dict[str, object]:
    cleaned_description, error = _write_text(
        description, "description", MAX_WRITE_EVENT_DESCRIPTION_CHARACTERS
    )
    if error:
        return error
    if not isinstance(event_at, str):
        return _write_error(
            "validation_error", "event_at must be an ISO-8601 string", "event_at"
        )
    try:
        parsed_event_at = datetime.fromisoformat(event_at.strip())
    except ValueError:
        return _write_error(
            "validation_error",
            "event_at must be a valid ISO-8601 datetime",
            "event_at",
        )
    if parsed_event_at.tzinfo is None or parsed_event_at.utcoffset() is None:
        return _write_error(
            "validation_error",
            "event_at must include a timezone offset",
            "event_at",
        )

    chapter = None
    if chapter_number is not None:
        if (
            isinstance(chapter_number, bool)
            or not isinstance(chapter_number, int)
            or chapter_number <= 0
        ):
            return _write_error(
                "validation_error",
                "chapter_number must be greater than zero",
                "chapter_number",
            )
        chapter = story_service.get_chapter_by_number(chapter_number)
        if chapter is None:
            return _write_error(
                "chapter_not_found",
                f"chapter {chapter_number} does not exist",
                "chapter_number",
            )

    character = None
    if character_name is not None:
        cleaned_name, error = _write_text(
            character_name, "character_name", MAX_NAME_CHARACTERS
        )
        if error:
            return error
        character = story_service.get_character_by_name(cleaned_name)
        if character is None:
            return _write_error(
                "character_not_found",
                f"character '{cleaned_name}' does not exist",
                "character_name",
            )

    try:
        event, created = story_service.add_story_event_if_new(
            cleaned_description,
            parsed_event_at,
            chapter.id if chapter else None,
            character.id if character else None,
        )
    except (LookupError, ValueError) as exc:
        return _write_error("validation_error", str(exc))
    return {
        "ok": True,
        "action": "created" if created else "unchanged",
        "event": {
            "description": event.description,
            "event_at": event.event_at.isoformat(),
            "chapter_number": chapter.number if chapter else None,
            "character_name": character.name if character else None,
            "created_at": event.created_at.isoformat(),
        },
    }


def add_character_fact_result(
    story_service: StoryService, character_name: str, fact: str
) -> dict[str, object]:
    cleaned_name, error = _write_text(
        character_name, "character_name", MAX_NAME_CHARACTERS
    )
    if error:
        return error
    cleaned_fact, error = _write_text(
        fact, "fact", MAX_WRITE_FACT_CHARACTERS
    )
    if error:
        return error
    character = story_service.get_character_by_name(cleaned_name)
    if character is None:
        return _write_error(
            "character_not_found",
            f"character '{cleaned_name}' does not exist",
            "character_name",
        )
    try:
        saved_fact, created = story_service.add_character_fact_if_new(
            character.id, cleaned_fact
        )
    except (LookupError, ValueError) as exc:
        return _write_error("validation_error", str(exc))
    return {
        "ok": True,
        "action": "created" if created else "unchanged",
        "character": {"name": character.name},
        "fact": {
            "text": saved_fact.fact,
            "created_at": saved_fact.created_at.isoformat(),
        },
    }


def update_relationship_result(
    story_service: StoryService,
    character_a: str,
    character_b: str,
    relationship_type: str,
    description: str = "",
) -> dict[str, object]:
    cleaned_a, error = _write_text(
        character_a, "character_a", MAX_NAME_CHARACTERS
    )
    if error:
        return error
    cleaned_b, error = _write_text(
        character_b, "character_b", MAX_NAME_CHARACTERS
    )
    if error:
        return error
    if cleaned_a.casefold() == cleaned_b.casefold():
        return _write_error(
            "validation_error",
            "character_a and character_b must be different",
            "character_b",
        )
    cleaned_type, error = _write_text(
        relationship_type,
        "relationship_type",
        MAX_RELATIONSHIP_TYPE_CHARACTERS,
    )
    if error:
        return error
    cleaned_description, error = _write_text(
        description,
        "description",
        MAX_WRITE_RELATIONSHIP_DESCRIPTION_CHARACTERS,
        allow_empty=True,
    )
    if error:
        return error

    first = story_service.get_character_by_name(cleaned_a)
    if first is None:
        return _write_error(
            "character_not_found",
            f"character '{cleaned_a}' does not exist",
            "character_a",
        )
    second = story_service.get_character_by_name(cleaned_b)
    if second is None:
        return _write_error(
            "character_not_found",
            f"character '{cleaned_b}' does not exist",
            "character_b",
        )
    try:
        relationship, action = story_service.update_relationship(
            first.id,
            second.id,
            cleaned_type,
            cleaned_description,
        )
    except (LookupError, ValueError) as exc:
        return _write_error("relationship_conflict", str(exc))
    source = story_service.get_character(relationship.source_character_id)
    target = story_service.get_character(relationship.target_character_id)
    return {
        "ok": True,
        "action": action,
        "relationship": {
            "character_a": source.name,
            "character_b": target.name,
            "relationship_type": relationship.relationship_type,
            "description": relationship.description,
            "created_at": relationship.created_at.isoformat(),
            "updated_at": relationship.updated_at.isoformat(),
        },
    }


def add_lore_entry_result(
    story_service: StoryService, topic: str, content: str
) -> dict[str, object]:
    cleaned_topic, error = _write_text(
        topic, "topic", MAX_LORE_TOPIC_CHARACTERS
    )
    if error:
        return error
    cleaned_content, error = _write_text(
        content, "content", MAX_LORE_CONTENT_CHARACTERS
    )
    if error:
        return error
    try:
        entry, created = story_service.create_lore_if_new(
            cleaned_topic, cleaned_content
        )
    except ValueError as exc:
        return _write_error("validation_error", str(exc))
    return {
        "ok": True,
        "action": "created" if created else "unchanged",
        "lore_entry": {
            "topic": entry.title,
            "content": entry.content,
            "created_at": entry.created_at.isoformat(),
            "updated_at": entry.updated_at.isoformat(),
        },
    }


def get_recent_chapters_result(
    story_service: StoryService, count: int
) -> dict[str, object]:
    chapters = story_service.get_recent_chapters(count)
    return {
        "count": len(chapters),
        "chapters": [_chapter_payload(chapter) for chapter in chapters],
    }


def get_timeline_result(
    story_service: StoryService,
    start_chapter: int | None = None,
    end_chapter: int | None = None,
) -> dict[str, object]:
    events = story_service.get_timeline_events(start_chapter, end_chapter)
    chapter_numbers: dict[int, int] = {}
    character_names: dict[int, str] = {}
    payloads: list[dict[str, object]] = []

    for event in events:
        if event.chapter_id is not None and event.chapter_id not in chapter_numbers:
            chapter = story_service.get_chapter(event.chapter_id)
            if chapter is not None:
                chapter_numbers[event.chapter_id] = chapter.number
        if event.character_id is not None and event.character_id not in character_names:
            character = story_service.get_character(event.character_id)
            if character is not None:
                character_names[event.character_id] = character.name
        payloads.append(
            {
                "description": event.description,
                "event_at": event.event_at.isoformat(),
                "chapter_number": chapter_numbers.get(event.chapter_id),
                "character_name": character_names.get(event.character_id),
            }
        )

    return {
        "start_chapter": start_chapter,
        "end_chapter": end_chapter,
        "events": payloads,
    }


def search_lore_result(
    story_service: StoryService, query: str
) -> dict[str, object]:
    entries = story_service.search_lore(query)
    return {
        "query": query.strip(),
        "entries": [
            {
                "title": entry.title,
                "content": entry.content,
                "created_at": entry.created_at.isoformat(),
                "updated_at": entry.updated_at.isoformat(),
            }
            for entry in entries
        ],
    }


def get_relationship_result(
    story_service: StoryService,
    character_a: str,
    character_b: str,
) -> dict[str, object]:
    if character_a.strip().casefold() == character_b.strip().casefold():
        raise ValueError("character_a and character_b must be different")

    first = story_service.get_character_by_name(character_a)
    second = story_service.get_character_by_name(character_b)
    first_name = first.name if first is not None else character_a.strip()
    second_name = second.name if second is not None else character_b.strip()
    empty_result = {
        "found": False,
        "character_a": first_name,
        "character_b": second_name,
        "relationship_type": None,
        "description": None,
        "direction": None,
    }
    if first is None or second is None:
        return empty_result

    relationship = story_service.get_relationship(first.id, second.id)
    direction = "character_a_to_character_b"
    if relationship is None:
        relationship = story_service.get_relationship(second.id, first.id)
        direction = "character_b_to_character_a"
    if relationship is None:
        return empty_result

    return {
        "found": True,
        "character_a": first.name,
        "character_b": second.name,
        "relationship_type": relationship.relationship_type,
        "description": relationship.description,
        "direction": direction,
    }


def _validated_unique_strings(
    values: list[str],
    field_name: str,
    maximum_count: int,
    maximum_length: int,
    *,
    allow_empty_list: bool,
) -> list[str]:
    if not values and not allow_empty_list:
        raise ValueError(f"{field_name} must contain at least one value")
    if len(values) > maximum_count:
        raise ValueError(
            f"{field_name} must contain no more than {maximum_count} values"
        )

    cleaned_values: list[str] = []
    seen: set[str] = set()
    for value in values:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError(f"{field_name} values must not be empty")
        if len(cleaned) > maximum_length:
            raise ValueError(
                f"{field_name} values must not exceed {maximum_length} characters"
            )
        key = cleaned.casefold()
        if key in seen:
            raise ValueError(f"{field_name} values must be unique")
        seen.add(key)
        cleaned_values.append(cleaned)
    return cleaned_values


def _excerpt(
    value: str, maximum_length: int, *, from_end: bool = False
) -> tuple[str, bool]:
    if len(value) <= maximum_length:
        return value, False
    if from_end:
        return value[-maximum_length:], True
    return value[:maximum_length], True


def get_scene_context_result(
    story_service: StoryService,
    characters: list[str],
    current_chapter: int | None = None,
    recent_chapter_count: int = 2,
    lore_queries: list[str] | None = None,
) -> dict[str, object]:
    requested_characters = _validated_unique_strings(
        characters,
        "characters",
        MAX_SCENE_CHARACTERS,
        MAX_NAME_CHARACTERS,
        allow_empty_list=False,
    )
    if current_chapter is not None and current_chapter <= 0:
        raise ValueError("current_chapter must be greater than zero")
    if not 0 <= recent_chapter_count <= MAX_SCENE_RECENT_CHAPTERS:
        raise ValueError(
            "recent_chapter_count must be between 0 and "
            f"{MAX_SCENE_RECENT_CHAPTERS}"
        )
    requested_lore = _validated_unique_strings(
        lore_queries or [],
        "lore_queries",
        MAX_SCENE_LORE_QUERIES,
        MAX_QUERY_CHARACTERS,
        allow_empty_list=True,
    )

    character_payloads: list[dict[str, object]] = []
    missing_characters: list[str] = []
    found_by_requested_name: dict[str, bool] = {}
    for requested_name in requested_characters:
        result = get_character_result(story_service, requested_name)
        found = bool(result["found"])
        found_by_requested_name[requested_name.casefold()] = found
        if not found:
            missing_characters.append(requested_name)
            character_payloads.append(
                {
                    "requested_name": requested_name,
                    "found": False,
                    "name": None,
                    "description": None,
                    "description_truncated": False,
                    "facts": [],
                    "facts_truncated": False,
                }
            )
            continue

        description, description_truncated = _excerpt(
            str(result["description"]), MAX_DESCRIPTION_CHARACTERS
        )
        raw_facts = result["facts"]
        facts: list[str] = []
        fact_text_truncated = False
        for fact in raw_facts[:MAX_SCENE_FACTS_PER_CHARACTER]:
            fact_excerpt, was_truncated = _excerpt(
                fact, MAX_FACT_CHARACTERS
            )
            facts.append(fact_excerpt)
            fact_text_truncated = fact_text_truncated or was_truncated
        character_payloads.append(
            {
                "requested_name": requested_name,
                "found": True,
                "name": result["name"],
                "description": description,
                "description_truncated": description_truncated,
                "facts": facts,
                "facts_truncated": (
                    len(raw_facts) > MAX_SCENE_FACTS_PER_CHARACTER
                    or fact_text_truncated
                ),
            }
        )

    relationship_payloads: list[dict[str, object]] = []
    for first_index, first_name in enumerate(requested_characters):
        for second_name in requested_characters[first_index + 1 :]:
            both_found = (
                found_by_requested_name[first_name.casefold()]
                and found_by_requested_name[second_name.casefold()]
            )
            if not both_found:
                relationship_payloads.append(
                    {
                        "character_a": first_name,
                        "character_b": second_name,
                        "found": False,
                        "relationship_type": None,
                        "description": None,
                        "description_truncated": False,
                        "direction": None,
                        "missing_reason": "character_not_found",
                    }
                )
                continue

            result = get_relationship_result(
                story_service, first_name, second_name
            )
            description = result["description"]
            if description is None:
                description_excerpt = None
                description_truncated = False
            else:
                description_excerpt, description_truncated = _excerpt(
                    str(description),
                    MAX_RELATIONSHIP_DESCRIPTION_CHARACTERS,
                )
            relationship_payloads.append(
                {
                    "character_a": result["character_a"],
                    "character_b": result["character_b"],
                    "found": result["found"],
                    "relationship_type": result["relationship_type"],
                    "description": description_excerpt,
                    "description_truncated": description_truncated,
                    "direction": result["direction"],
                    "missing_reason": (
                        None if result["found"] else "relationship_not_found"
                    ),
                }
            )

    recent_chapters = (
        story_service.get_recent_chapters(
            recent_chapter_count, up_to_number=current_chapter
        )
        if recent_chapter_count
        else []
    )
    chapter_payloads: list[dict[str, object]] = []
    for chapter in recent_chapters:
        content_excerpt, content_truncated = _excerpt(
            chapter.content,
            MAX_CHAPTER_EXCERPT_CHARACTERS,
            from_end=True,
        )
        chapter_payloads.append(
            {
                "number": chapter.number,
                "title": chapter.title,
                "content_excerpt": content_excerpt,
                "content_truncated": content_truncated,
            }
        )

    current_chapter_found = (
        story_service.get_chapter_by_number(current_chapter) is not None
        if current_chapter is not None
        else None
    )
    if current_chapter is not None:
        timeline_start = (
            min(chapter.number for chapter in recent_chapters)
            if recent_chapters
            else current_chapter
        )
        timeline_end = current_chapter
    else:
        timeline_start = None
        timeline_end = None
    timeline_result = get_timeline_result(
        story_service, timeline_start, timeline_end
    )
    raw_events = timeline_result["events"]
    selected_events = raw_events[-MAX_SCENE_TIMELINE_EVENTS:]
    timeline_payloads: list[dict[str, object]] = []
    for event in selected_events:
        description, description_truncated = _excerpt(
            event["description"], MAX_EVENT_DESCRIPTION_CHARACTERS
        )
        timeline_payloads.append(
            {
                "description": description,
                "description_truncated": description_truncated,
                "event_at": event["event_at"],
                "chapter_number": event["chapter_number"],
                "character_name": event["character_name"],
            }
        )

    lore_payloads: list[dict[str, object]] = []
    for query in requested_lore:
        search_result = search_lore_result(story_service, query)
        raw_entries = search_result["entries"]
        matches: list[dict[str, object]] = []
        for entry in raw_entries[:MAX_SCENE_LORE_MATCHES]:
            content_excerpt, content_truncated = _excerpt(
                entry["content"], MAX_LORE_EXCERPT_CHARACTERS
            )
            matches.append(
                {
                    "title": entry["title"],
                    "content_excerpt": content_excerpt,
                    "content_truncated": content_truncated,
                }
            )
        lore_payloads.append(
            {
                "query": query,
                "matches": matches,
                "matches_truncated": len(raw_entries) > MAX_SCENE_LORE_MATCHES,
            }
        )

    return {
        "canon_revision": StoryWorkspaceService(story_service).get_canon_revision(),
        "request": {
            "characters": requested_characters,
            "current_chapter": current_chapter,
            "recent_chapter_count": recent_chapter_count,
            "lore_queries": requested_lore,
        },
        "characters": character_payloads,
        "missing_characters": missing_characters,
        "relationships": relationship_payloads,
        "chapters": {
            "current_chapter": current_chapter,
            "current_chapter_found": current_chapter_found,
            "items": chapter_payloads,
        },
        "timeline": {
            "start_chapter": timeline_start,
            "end_chapter": timeline_end,
            "events": timeline_payloads,
            "events_truncated": len(raw_events) > MAX_SCENE_TIMELINE_EVENTS,
        },
        "lore": lore_payloads,
        "limits": {
            "characters": MAX_SCENE_CHARACTERS,
            "facts_per_character": MAX_SCENE_FACTS_PER_CHARACTER,
            "recent_chapters": MAX_SCENE_RECENT_CHAPTERS,
            "timeline_events": MAX_SCENE_TIMELINE_EVENTS,
            "lore_queries": MAX_SCENE_LORE_QUERIES,
            "lore_matches_per_query": MAX_SCENE_LORE_MATCHES,
        },
    }


def _resource_json(payload: dict[str, object]) -> str:
    return json.dumps(payload, ensure_ascii=False, indent=2)


def story_summary_resource_result(
    story_service: StoryService,
) -> dict[str, object]:
    metadata = StoryWorkspaceService(story_service).get_metadata()
    chapters = story_service.list_chapters()
    characters = story_service.list_characters()
    lore_entries = story_service.list_lore_entries()
    recent = (
        get_recent_chapters_result(story_service, min(3, len(chapters)))[
            "chapters"
        ]
        if chapters
        else []
    )
    timeline = get_timeline_result(story_service)["events"]
    latest = chapters[-1] if chapters else None
    if latest is None:
        overview = (
            metadata.premise[:MAX_RESOURCE_OVERVIEW_CHARACTERS]
            if metadata is not None
            else "No canonical chapters have been saved yet."
        )
    else:
        source = latest.summary or latest.content
        overview, _ = _excerpt(source, MAX_RESOURCE_OVERVIEW_CHARACTERS)

    recent_chapters = []
    for chapter in recent:
        summary, summary_truncated = _excerpt(
            str(chapter["summary"] or chapter["content"]),
            MAX_RESOURCE_OVERVIEW_CHARACTERS,
        )
        recent_chapters.append(
            {
                "number": chapter["number"],
                "title": chapter["title"],
                "summary": summary,
                "summary_truncated": summary_truncated,
            }
        )

    recent_events = []
    for event in timeline[-MAX_RESOURCE_SUMMARY_EVENTS:]:
        description, description_truncated = _excerpt(
            str(event["description"]), MAX_EVENT_DESCRIPTION_CHARACTERS
        )
        recent_events.append(
            {
                **event,
                "description": description,
                "description_truncated": description_truncated,
            }
        )

    return {
        "story": (
            {
                "title": metadata.title,
                "premise": metadata.premise,
                "genre": metadata.genre,
                "tone": metadata.tone,
                "setting_summary": metadata.setting_summary,
            }
            if metadata is not None
            else None
        ),
        "overview": overview,
        "latest_chapter_number": latest.number if latest else None,
        "counts": {
            "chapters": len(chapters),
            "characters": len(characters),
            "lore_entries": len(lore_entries),
            "timeline_events": len(timeline),
        },
        "recent_chapters": recent_chapters,
        "recent_events": recent_events,
        "recent_events_truncated": len(timeline) > MAX_RESOURCE_SUMMARY_EVENTS,
    }


def story_characters_resource_result(
    story_service: StoryService,
) -> dict[str, object]:
    characters = story_service.list_characters()
    items = []
    for character in characters[:MAX_RESOURCE_CHARACTERS]:
        description, description_truncated = _excerpt(
            character.description, MAX_RESOURCE_DESCRIPTION_CHARACTERS
        )
        items.append(
            {
                "name": character.name,
                "description": description,
                "description_truncated": description_truncated,
            }
        )
    return {
        "count": len(items),
        "total_count": len(characters),
        "characters": items,
        "truncated": len(characters) > MAX_RESOURCE_CHARACTERS,
    }


def story_timeline_resource_result(
    story_service: StoryService,
) -> dict[str, object]:
    events = get_timeline_result(story_service)["events"]
    selected = events[-MAX_RESOURCE_TIMELINE_EVENTS:]
    items = []
    for event in selected:
        description, description_truncated = _excerpt(
            str(event["description"]), MAX_EVENT_DESCRIPTION_CHARACTERS
        )
        items.append(
            {
                **event,
                "description": description,
                "description_truncated": description_truncated,
            }
        )
    return {
        "count": len(items),
        "total_count": len(events),
        "events": items,
        "truncated": len(events) > MAX_RESOURCE_TIMELINE_EVENTS,
    }


def story_chapter_resource_result(
    story_service: StoryService, number: int
) -> dict[str, object]:
    result = get_chapter_result(story_service, number)
    if not result["found"]:
        return {"found": False, "number": number, "error": "chapter_not_found"}
    content, content_truncated = _excerpt(
        str(result["content"]), MAX_RESOURCE_CHAPTER_CONTENT_CHARACTERS
    )
    return {
        **result,
        "content": content,
        "content_truncated": content_truncated,
    }


def story_character_resource_result(
    story_service: StoryService, name: str
) -> dict[str, object]:
    requested_name = unquote(name).strip()
    result = get_character_result(story_service, requested_name)
    if not result["found"]:
        return {
            "found": False,
            "requested_name": requested_name,
            "error": "character_not_found",
        }
    description, description_truncated = _excerpt(
        str(result["description"]), MAX_RESOURCE_DESCRIPTION_CHARACTERS
    )
    raw_facts = result["facts"]
    facts = []
    facts_text_truncated = False
    for fact in raw_facts[:MAX_RESOURCE_FACTS]:
        excerpt, was_truncated = _excerpt(
            str(fact), MAX_RESOURCE_FACT_CHARACTERS
        )
        facts.append(excerpt)
        facts_text_truncated = facts_text_truncated or was_truncated
    return {
        "found": True,
        "name": result["name"],
        "description": description,
        "description_truncated": description_truncated,
        "facts": facts,
        "facts_truncated": (
            len(raw_facts) > MAX_RESOURCE_FACTS or facts_text_truncated
        ),
    }


@server.resource(
    "story://summary",
    name="story_summary",
    title="Story Summary",
    description="Bounded overview of canonical story state and recent activity.",
    mime_type="application/json",
)
def story_summary_resource() -> str:
    return _resource_json(
        story_summary_resource_result(StoryService(Database(_database_path())))
    )


@server.resource(
    "story://characters",
    name="story_characters",
    title="Canonical Characters",
    description="Bounded directory of canonical character names and descriptions.",
    mime_type="application/json",
)
def story_characters_resource() -> str:
    return _resource_json(
        story_characters_resource_result(StoryService(Database(_database_path())))
    )


@server.resource(
    "story://timeline",
    name="story_timeline",
    title="Recent Story Timeline",
    description="Bounded recent canonical timeline events in chronological order.",
    mime_type="application/json",
)
def story_timeline_resource() -> str:
    return _resource_json(
        story_timeline_resource_result(StoryService(Database(_database_path())))
    )


@server.resource(
    "story://chapter/{number}",
    name="story_chapter",
    title="Canonical Chapter",
    description="Canonical metadata and bounded content for one chapter number.",
    mime_type="application/json",
)
def story_chapter_resource(number: int) -> str:
    return _resource_json(
        story_chapter_resource_result(
            StoryService(Database(_database_path())), number
        )
    )


@server.resource(
    "story://character/{name}",
    name="story_character",
    title="Canonical Character",
    description="Canonical description and bounded facts for one character.",
    mime_type="application/json",
)
def story_character_resource(name: str) -> str:
    return _resource_json(
        story_character_resource_result(
            StoryService(Database(_database_path())), name
        )
    )


@server.prompt(
    name="write_next_chapter",
    title="Write Next Chapter",
    description="Guide a client through context retrieval, drafting, continuity review, and a non-persistent change proposal.",
)
def write_next_chapter_prompt(
    chapter_number: PromptChapterNumber,
    brief: PromptBrief,
    characters: PromptCharacters = "",
) -> str:
    return f"""Write chapter {chapter_number} from this user brief:
{brief}

Focus characters: {characters or "infer only from the brief; do not invent canon"}

Workflow:
1. Read story://summary. Read story://character/{{name}} for named focus characters.
2. Call get_scene_context for bounded current character, relationship, recent chapter, timeline, and relevant lore context.
3. If older or paraphrased context may matter, call semantic_search_story. Treat semantic hits as leads, never canonical truth; verify important structured claims with exact read tools.
4. Write in manageable chunks. After producing each chunk, call append_to_draft immediately; this autosaves work but does not change canonical story state. Continue from get_current_draft, which returns a bounded summary, recent excerpt, and pending changes. Use get_draft_segment only when an older portion is specifically needed.
5. Extract durable candidate changes and store them with save_pending_draft_changes. They remain proposals, not canon.
6. Only when the user explicitly says the chapter is finished, extract continuity-relevant claims and call validate_story_claims. Report confirmed contradictions, likely inconsistencies, and insufficient canon separately. Do not treat "continue", "next", "looks good", or "okay" as finish approval.
7. Prepare a bounded durable-change proposal and call validate_story_change_proposal. Present every pending change for explicit accept/reject review. Wait for explicit user approval before any canonical commit.
8. After continuity review, call mark_draft_ready and then commit_draft with continuity_reviewed=true and complete accepted/rejected ID lists. Read canonical state back to verify it.

Autosave draft text automatically. Never promote it or proposed changes to canon without the explicit finish-and-review workflow, and never treat semantic similarity as proof."""


@server.prompt(
    name="check_draft_continuity",
    title="Check Draft Continuity",
    description="Guide a client through evidence-based continuity checking without rewriting or persistence.",
)
def check_draft_continuity_prompt(
    draft: PromptDraft,
    chapter_number: PromptChapterNumber = "unspecified",
) -> str:
    return f"""Check this unsaved draft for continuity at chapter {chapter_number}:

{draft}

Workflow:
1. Identify only continuity-relevant characters, relationships, knowledge claims, events, chronology, locations, states, and lore claims.
2. Read story://summary and focused story://character/{{name}} or story://chapter/{{number}} resources. Use get_scene_context and exact canonical tools where appropriate.
3. Use semantic_search_story only to locate potentially relevant older passages, then verify structured claims through exact tools.
4. Send objectively testable structured claims to validate_story_claims.
5. Produce a structured report separating confirmed_contradiction, likely_inconsistency, and insufficient_canon. Missing canon is unknown, not an error.
6. Do not flag style unless it conflicts with canon. Do not modify the draft and do not call write tools."""


@server.prompt(
    name="review_story_changes",
    title="Review Story Changes",
    description="Guide a client through reviewing durable story-state proposals before any controlled writes.",
)
def review_story_changes_prompt(
    source_text: PromptSourceText,
    proposal: PromptProposal,
) -> str:
    return f"""Review this proposed persistent story-state change set.

Source text:
{source_text}

Proposal:
{proposal}

Workflow:
1. Confirm each item is durable, consequential, and supported by an exact source excerpt. Reject transient description, repeated canon, unsupported inference, and stylistic detail.
2. Retrieve focused canonical resources or exact read tools to check identities, duplicates, relationships, chronology, and lore. Semantic search may locate evidence but is not canonical proof.
3. Call validate_story_change_proposal with the source text and structured proposal.
4. Present items grouped as ready, already canonical, needs review, or rejected, including validation evidence and the specific controlled write tool for ready items.
5. Do not call create_character, save_chapter, add_story_event, add_character_fact, update_relationship, or add_lore_entry until the user explicitly approves individual changes."""


@server.tool()
def get_character(name: str) -> dict[str, object]:
    """Retrieve canonical character details and facts by exact name.

    Use this before guessing a character's identity, traits, or established facts.
    Name matching is case-insensitive. This tool is read-only.
    """
    story_service = StoryService(Database(_database_path()))
    return get_character_result(story_service, name)


@server.tool()
def get_chapter(number: int) -> dict[str, object]:
    """Retrieve the canonical text and metadata for one chapter number.

    Use this when answering about a specific chapter instead of reconstructing
    its contents from memory. This tool is read-only.
    """
    story_service = StoryService(Database(_database_path()))
    return get_chapter_result(story_service, number)


@server.tool()
def get_recent_chapters(count: int) -> dict[str, object]:
    """Retrieve the newest canonical chapters, newest chapter first.

    Use this to recover recent manuscript context before continuing or reviewing
    the story. Count must be between 1 and 100. This tool is read-only.
    """
    story_service = StoryService(Database(_database_path()))
    return get_recent_chapters_result(story_service, count)


@server.tool()
def get_timeline(
    start_chapter: int | None = None,
    end_chapter: int | None = None,
) -> dict[str, object]:
    """Retrieve canonical story events in chronological order.

    Use this to verify chronology and continuity rather than guessing event
    order. Optional inclusive chapter bounds must be positive. Read-only.
    """
    story_service = StoryService(Database(_database_path()))
    return get_timeline_result(story_service, start_chapter, end_chapter)


@server.tool()
def search_lore(query: str) -> dict[str, object]:
    """Search canonical world lore by title and content.

    Use this before inventing setting rules, history, places, or terminology.
    Matching is case-insensitive and this tool is read-only.
    """
    story_service = StoryService(Database(_database_path()))
    return search_lore_result(story_service, query)


@server.tool()
def get_relationship(character_a: str, character_b: str) -> dict[str, object]:
    """Retrieve the canonical directed relationship between two characters.

    Use this before assuming how two characters relate. Both directions are
    checked and the stored direction is reported. This tool is read-only.
    """
    story_service = StoryService(Database(_database_path()))
    return get_relationship_result(story_service, character_a, character_b)


@server.tool()
def get_scene_context(
    characters: SceneCharacters,
    current_chapter: SceneChapterNumber | None = None,
    recent_chapter_count: SceneRecentChapterCount = 2,
    lore_queries: SceneLoreQueries | None = None,
) -> dict[str, object]:
    """Gather bounded canonical context for writing or reasoning about a scene.

    Prefer this read-only tool when a scene involves one or more characters and
    needs their facts, pairwise relationships, nearby chapters, recent timeline
    events, or explicitly requested lore. It avoids repeated low-level lookups
    and clearly marks missing or truncated data instead of guessing.
    """
    story_service = StoryService(Database(_database_path()))
    return get_scene_context_result(
        story_service,
        characters,
        current_chapter,
        recent_chapter_count,
        lore_queries,
    )


@server.tool(annotations=READ_ONLY_ANNOTATIONS)
def semantic_search_story(
    query: str,
    limit: SemanticResultLimit = 5,
    source_types: SemanticSourceTypes | None = None,
) -> dict[str, object]:
    """Find semantically related canonical story passages using a local index.

    Use this read-only tool to locate relevant chapter passages, summaries,
    lore, events, or character-fact text when wording may differ. Results are
    retrieval hints with canonical source metadata, not authoritative answers
    about structured facts, relationships, or chronology. The local index must
    be rebuilt by the admin CLI after relevant canon changes. No model download
    or external API call is allowed from this read path.
    """
    story_service = StoryService(Database(_database_path()))
    return semantic_search_story_result(
        story_service, query, limit, source_types
    )


@server.tool(annotations=READ_ONLY_ANNOTATIONS)
def validate_story_claims(claims: list[StoryClaim]) -> dict[str, object]:
    """Compare bounded structured draft claims with canonical story state.

    Codex must extract claims from draft prose before calling this tool and must
    produce the final continuity report itself. Checks use exact normalized
    state only; they do not perform semantic interpretation or call a model.
    Results are confirmed, contradicted, or unknown. Missing canon is unknown,
    never automatically a contradiction. Knowledge checks recognize only
    explicit `Knows: ...` and `Does not know: ...` character facts. Read-only.
    """
    story_service = StoryService(Database(_database_path()))
    return validate_story_claims_result(story_service, claims)


@server.tool(annotations=READ_ONLY_ANNOTATIONS)
def validate_story_change_proposal(
    text: str,
    proposal: StoryChangeProposal,
    chapter_number: int | None = None,
) -> dict[str, object]:
    """Validate a Codex-authored story-change proposal without persisting it.

    Codex should first reason over the supplied scene and prepare only durable,
    consequential candidate changes. This tool then checks bounds, exact source
    evidence, character/chapter references, and practical canon duplicates. It
    never writes to SQLite. Review the annotated result before calling any write
    tool; this tool does not perform model extraction itself.
    """
    story_service = StoryService(Database(_database_path()))
    return validate_story_change_proposal_result(
        story_service, text, proposal, chapter_number
    )


@server.tool(annotations=READ_ONLY_ANNOTATIONS)
def get_story_status() -> dict[str, object]:
    """Return bounded setup, canonical chapter, draft, and proposal status.

    Use this at the start of a writing session. It does not return full draft
    text and does not mutate either draft or canonical state.
    """
    try:
        return get_story_status_result(StoryService(Database(_database_path())))
    except DatabaseSchemaError as exc:
        return _write_error(exc.code, str(exc))


@server.tool(annotations=READ_ONLY_ANNOTATIONS)
def get_current_draft() -> dict[str, object]:
    """Return bounded working context for the active persistent draft.

    The response includes the summary-so-far, the most recent draft excerpt,
    length, autosave time, and bounded pending changes. It deliberately omits
    older full text so long chapters do not consume the context window.
    """
    return get_current_draft_result(StoryService(Database(_database_path())))


@server.tool(annotations=READ_ONLY_ANNOTATIONS)
def get_draft_segment(
    start: DraftSegmentStart = 0,
    max_characters: DraftSegmentSize = 4_000,
) -> dict[str, object]:
    """Read one bounded segment of the active draft by character offset.

    Use this only when an older part of a long draft is specifically required.
    It is read-only and reports whether more text follows.
    """
    return get_draft_segment_result(
        StoryService(Database(_database_path())), start, max_characters
    )


@server.tool(annotations=WRITE_ANNOTATIONS)
def initialize_story(
    title: SetupTitle,
    premise: SetupPremise,
    genre: SetupShortText,
    tone: SetupShortText,
    setting_summary: SetupSetting,
    main_character_name: SetupCharacterName,
    main_character_description: SetupCharacterDescription = "",
    initial_character_facts: SetupFacts | None = None,
    initial_lore: SetupLore | None = None,
    opening_event: InitialStoryEvent | None = None,
) -> dict[str, object]:
    """Initialize one empty story from details supplied conversationally.

    Before calling, ask for any missing title, premise, genre, tone, setting,
    and main-character name together in a compact question. Do not ask again
    for information the user already supplied and do not invent required
    details. Character description, facts, lore, and opening event are optional.

    The complete foundation is written in one transaction. This tool refuses
    initialized or non-empty databases and never resets or overwrites canon.
    After success, confirm naturally and offer to develop the world, add
    characters, outline chapter 1, or begin writing.
    """
    setup = NewStorySetup(
        title=title,
        premise=premise,
        genre=genre,
        tone=tone,
        setting_summary=setting_summary,
        main_character_name=main_character_name,
        main_character_description=main_character_description,
        initial_character_facts=initial_character_facts or [],
        initial_lore_entries=initial_lore or [],
        opening_event=opening_event,
    )
    return initialize_story_result(
        StoryService(Database(_database_path())), setup
    )


@server.tool(annotations=WRITE_ANNOTATIONS)
def save_draft(
    chapter_number: DraftChapterNumber,
    title: DraftTitle,
    content: DraftContent,
    summary_so_far: DraftSummary = "",
) -> dict[str, object]:
    """Autosave a new draft or a non-destructive extended version of it.

    Existing autosaved content must remain an exact prefix, preventing an AI
    client from silently replacing prior work. This changes draft storage only;
    it never creates a canonical chapter or other canon.
    """
    return save_draft_result(
        StoryService(Database(_database_path())),
        chapter_number,
        title,
        content,
        summary_so_far,
    )


@server.tool(annotations=WRITE_ANNOTATIONS)
def append_to_draft(
    chapter_number: DraftChapterNumber,
    title: DraftTitle,
    content_chunk: DraftChunk,
    summary_so_far: DraftSummary | None = None,
) -> dict[str, object]:
    """Append and immediately autosave one generated chapter chunk.

    Call this after every writing response. It preserves earlier content and
    updates the draft timestamp but never changes canonical story state.
    """
    return append_to_draft_result(
        StoryService(Database(_database_path())),
        chapter_number,
        title,
        content_chunk,
        summary_so_far,
    )


@server.tool(annotations=WRITE_ANNOTATIONS)
def replace_current_draft(
    content: DraftContent,
    expected_draft_revision: DraftRevision,
    summary_so_far: DraftSummary | None = None,
) -> dict[str, object]:
    """Replace active draft text after an explicit user rewrite request.

    First call get_current_draft and read any needed segments, then provide the
    returned revision. A stale revision is rejected rather than overwriting a
    newer autosave. This affects draft text only: it never changes canon,
    commits a chapter, or accepts pending proposals.
    """
    return replace_current_draft_result(
        StoryService(Database(_database_path())),
        content,
        expected_draft_revision,
        summary_so_far,
    )


@server.tool(annotations=WRITE_ANNOTATIONS)
def save_pending_draft_changes(
    changes: list[PendingChange],
) -> dict[str, object]:
    """Store bounded Codex-authored canon proposals alongside the draft.

    This does not make any proposal canonical. Exact structured duplicates are
    returned unchanged. Each proposal still needs an explicit accept/reject
    decision during chapter commit.
    """
    return save_pending_draft_changes_result(
        StoryService(Database(_database_path())), changes
    )


@server.tool(annotations=WRITE_ANNOTATIONS)
def mark_draft_ready() -> dict[str, object]:
    """Freeze the active draft after an explicit chapter-finished instruction.

    Do not call this for casual approval such as "okay" or "looks good". It
    prevents further appends but does not create canonical state.
    """
    return mark_draft_ready_result(StoryService(Database(_database_path())))


@server.tool(annotations=WRITE_ANNOTATIONS)
def commit_draft(
    accepted_change_ids: DraftChangeIds,
    rejected_change_ids: DraftChangeIds,
    continuity_reviewed: bool,
) -> dict[str, object]:
    """Atomically promote a finished reviewed draft and accepted changes.

    The draft must already be ready, continuity_reviewed must be true, and each
    pending proposal needs an explicit accepted or rejected ID. Failure rolls
    back the chapter, decisions, and all canonical changes together.
    """
    return commit_draft_result(
        StoryService(Database(_database_path())),
        accepted_change_ids,
        rejected_change_ids,
        continuity_reviewed,
    )


@server.tool(annotations=READ_ONLY_ANNOTATIONS)
def get_story_versions(limit: VersionLimit = 10) -> dict[str, object]:
    """List bounded recoverable canonical chapter-commit versions.

    Version metadata is read-only and excludes snapshot contents. Call this
    before undo_last_commit so the latest version ID and chapter are explicit.
    """
    return get_story_versions_result(
        StoryService(Database(_database_path())), limit
    )


@server.tool(annotations=READ_ONLY_ANNOTATIONS)
def get_recent_canon_changes(
    count: RecentCanonChangeCount = 3,
) -> dict[str, object]:
    """Return recent active canonical chapter-commit receipts, newest first.

    Use this at a new session or when recent durable changes are needed without
    rereading full chapters. Results are bounded audit summaries; structured
    canonical tables and exact read tools remain authoritative. Undone commits
    are excluded. This tool is read-only.
    """
    return get_recent_canon_changes_result(
        StoryService(Database(_database_path())), count
    )


@server.tool(annotations=DESTRUCTIVE_ANNOTATIONS)
def undo_last_commit(expected_version_id: VersionId) -> dict[str, object]:
    """Restore canon to immediately before the latest chapter commit.

    Call only after explicit user intent. The expected version must equal the
    latest unrestored version, preventing stale or ambiguous rollback. Draft
    state is separate and is not restored. Derived semantic data is removed and
    must be rebuilt before semantic search can return results.
    """
    return undo_last_commit_result(
        StoryService(Database(_database_path())), expected_version_id
    )


@server.tool(annotations=WRITE_ANNOTATIONS)
def create_character(name: str, description: str = "") -> dict[str, object]:
    """Create one explicitly accepted canonical character.

    Use this when a reviewed proposal introduces a genuinely new character.
    Repeating the same name and description is unchanged; a conflicting
    description is rejected rather than silently overwriting canon.
    """
    story_service = StoryService(Database(_database_path()))
    return create_character_result(story_service, name, description)


@server.tool(annotations=WRITE_ANNOTATIONS)
def save_chapter(
    number: int,
    title: str,
    content: str,
    summary: str | None = None,
    allow_update: bool = False,
) -> dict[str, object]:
    """Persist an accepted canonical chapter without accidental replacement.

    Use this after the user accepts a chapter or explicitly asks to save it.
    Existing chapter numbers are rejected unless allow_update is explicitly true.
    This is a controlled write tool; it does not extract other story state.
    """
    story_service = StoryService(Database(_database_path()))
    return save_chapter_result(
        story_service, number, title, content, summary, allow_update
    )


@server.tool(annotations=WRITE_ANNOTATIONS)
def add_story_event(
    description: str,
    event_at: str,
    chapter_number: int | None = None,
    character_name: str | None = None,
) -> dict[str, object]:
    """Record one accepted important event in the canonical timeline.

    Use this only for an event the user wants persisted. event_at must be a
    timezone-aware ISO-8601 datetime. Optional chapter and character references
    must already exist. Exact repeats are returned unchanged.
    """
    story_service = StoryService(Database(_database_path()))
    return add_story_event_result(
        story_service,
        description,
        event_at,
        chapter_number,
        character_name,
    )


@server.tool(annotations=WRITE_ANNOTATIONS)
def add_character_fact(character_name: str, fact: str) -> dict[str, object]:
    """Add one accepted canonical fact to an existing character.

    Use this when the user explicitly accepts a durable character fact. The
    character must already exist. Exact normalized duplicates are unchanged.
    """
    story_service = StoryService(Database(_database_path()))
    return add_character_fact_result(story_service, character_name, fact)


@server.tool(annotations=WRITE_ANNOTATIONS)
def update_relationship(
    character_a: str,
    character_b: str,
    relationship_type: str,
    description: str = "",
) -> dict[str, object]:
    """Create or update one accepted canonical character relationship.

    Use this after the user establishes or changes how two existing characters
    relate. Reversing the supplied names addresses the same pair and cannot
    create a duplicate relationship. Repeating the same values is unchanged.
    """
    story_service = StoryService(Database(_database_path()))
    return update_relationship_result(
        story_service,
        character_a,
        character_b,
        relationship_type,
        description,
    )


@server.tool(annotations=WRITE_ANNOTATIONS)
def add_lore_entry(topic: str, content: str) -> dict[str, object]:
    """Add one accepted canonical world or setting lore entry.

    Use this when the user explicitly approves durable lore. An exact normalized
    topic/content repeat is unchanged; different content is kept as a separate
    entry rather than silently replacing canon.
    """
    story_service = StoryService(Database(_database_path()))
    return add_lore_entry_result(story_service, topic, content)


@server.tool(annotations=READ_ONLY_ANNOTATIONS)
def list_story_projects() -> dict[str, object]:
    """List bounded registered story projects without exposing file paths.

    Use this when the user asks what stories exist or names a story to switch
    to without supplying its generated project ID. Match the display name, then
    call select_story_project explicitly; listing alone never changes selection.
    """
    return list_story_projects_result(_project_registry())


@server.tool(annotations=WRITE_ANNOTATIONS)
def create_story_project(display_name: ProjectDisplayName) -> dict[str, object]:
    """Create and select a new empty isolated story project.

    The display name is only user-facing metadata and is never used as a path.
    The server generates the project ID and database filename internally. This
    explicit create call selects the new project so initialize_story can safely
    create its canonical foundation next. It never overwrites another project.
    """
    return create_story_project_result(_project_registry(), display_name)


@server.tool(annotations=WRITE_ANNOTATIONS)
def select_story_project(project_id: ProjectId) -> dict[str, object]:
    """Explicitly switch all subsequent story tools to a registered project.

    Accepts only a generated project ID returned by list_story_projects. Raw
    paths, filenames, display names, and unregistered IDs are rejected.
    Selection is persisted across MCP server restarts.
    """
    return select_story_project_result(_project_registry(), project_id)


@server.tool(annotations=DESTRUCTIVE_ANNOTATIONS)
def delete_story_project(
    project_id: ProjectId,
    confirmation_name: ProjectConfirmationName,
    delete_selected: bool = False,
) -> dict[str, object]:
    """Permanently delete one registered project after explicit confirmation.

    Resolve the target with list_story_projects first. confirmation_name must
    exactly match its display name. A selected project is rejected unless
    delete_selected is explicitly true; successful selected deletion clears
    selection and never switches silently. No filesystem path is accepted.
    """
    return delete_story_project_result(
        _project_registry(),
        project_id,
        confirmation_name,
        delete_selected,
    )


@server.tool(annotations=READ_ONLY_ANNOTATIONS)
def get_current_story_project() -> dict[str, object]:
    """Return the selected project, initialization state, and story title.

    No database path or internal filename is returned. This tool is read-only
    and never changes project selection.
    """
    return get_current_story_project_result(_project_registry())


@server.tool(annotations=READ_ONLY_ANNOTATIONS)
def get_project_health(project_id: str | None = None) -> dict[str, object]:
    """Inspect selected or registered story health, without repair or migration.

    Checks bounded metadata and references, not model reasoning. Active drafts
    are normal. Full snapshot/vector verification is an explicit CLI deep check.
    No filesystem path can be supplied or returned.
    """
    root = _projects_directory()
    if project_id is not None or os.getenv("STORY_AGENT_PROJECTS_DIR") or (root / "project_registry.db").exists():
        return DiagnosticsService(root).get_project_health(project_id)
    return DiagnosticsService(database_path=_database_path()).get_project_health()


@server.tool(annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=False, openWorldHint=False))
def export_story(
    format: Literal["epub", "txt"] = "epub",
    project_id: str | None = None,
    profile: Literal["reader", "plain", "preview"] = "reader",
    author: str = "",
    include_draft: bool = False,
    include_toc: bool = True,
    include_chapter_numbers: bool = True,
    include_chapter_titles: bool = True,
) -> dict[str, object]:
    """Create a reader EPUB/TXT from canon; never commit, migrate or change SQLite.

    Drafts require profile='preview' and include_draft=True and are labeled DRAFT.
    Files are created only in controlled export storage, not arbitrary paths.
    Returns a bounded file resource URI. No cover is generated or added by MCP;
    a user-selected local cover can be supplied through the CLI instead.
    The write annotation describes creating an export file, NOT changing canon.
    """
    try:
        return ReaderExportService(_projects_directory()).export_story(format,
            project_id=project_id, profile=profile, author=author, include_draft=include_draft,
            include_toc=include_toc, include_chapter_numbers=include_chapter_numbers,
            include_chapter_titles=include_chapter_titles)
    except (ExportError, DatabaseSchemaError, ProjectRegistryError) as exc:
        return {"ok": False, "error": {"code": exc.code, "message": str(exc)}}
    except (OSError, sqlite3.Error):
        return {"ok": False, "error": {"code": "export_unavailable", "message": "Project or export storage is unavailable."}}


@server.resource("story://exports/{project_id}/{filename}", name="reader_export",
                 description="Generated reader EPUB/TXT bytes, at most 64 MiB. Registered project IDs and safe filenames only.",
                 mime_type="application/octet-stream")
def reader_export_resource(project_id: str, filename: str) -> bytes:
    return ReaderExportService(_projects_directory()).read_export(project_id, unquote(filename))


if __name__ == "__main__":
    server.run(transport="stdio")
