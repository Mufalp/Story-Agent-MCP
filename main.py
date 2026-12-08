import argparse
import json
import os
import sqlite3
import sys
from dataclasses import asdict, is_dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

from database import Database, DatabaseSchemaError
from services import (
    ReaderExportService,
    ExportError,
    StoryBackupService,
    BackupError,
    DiagnosticsService,
    FastEmbedder,
    InitialLoreEntry,
    InitialStoryEvent,
    NewStorySetup,
    ProjectRegistry,
    RetrievalService,
    StoryService,
    StoryWorkspaceService,
)
from services.retrieval_service import DEFAULT_EMBEDDING_MODEL


DEFAULT_DATABASE = Path("data/story_agent.db")


def _json_default(value: Any) -> str:
    if isinstance(value, datetime):
        return value.isoformat()
    if is_dataclass(value):
        return asdict(value)
    raise TypeError(f"Cannot serialize {type(value).__name__}")


def _print(value: Any) -> None:
    if isinstance(value, list):
        payload = [asdict(item) if is_dataclass(item) else item for item in value]
    elif is_dataclass(value):
        payload = asdict(value)
    else:
        payload = value
    print(json.dumps(payload, indent=2, default=_json_default))


def run_init_wizard(
    workspace: StoryWorkspaceService,
    input_fn=input,
    output_fn=print,
) -> dict[str, object] | None:
    """Collect a bounded initial canon without putting SQL in the CLI."""
    block_reason = workspace.initialization_block_reason()
    if block_reason is not None:
        raise ValueError(block_reason)
    output_fn("New story setup (blank optional entries finish that section).")
    title = input_fn("Story title: ")
    premise = input_fn("Premise / concept: ")
    genre = input_fn("Genre: ")
    tone = input_fn("Tone: ")
    setting = input_fn("Setting summary: ")
    main_name = input_fn("Main character name: ")
    main_description = input_fn("Main character description (optional): ")

    facts: list[str] = []
    while True:
        fact = input_fn("Initial character fact (blank to finish): ").strip()
        if not fact:
            break
        facts.append(fact)

    lore: list[InitialLoreEntry] = []
    while True:
        topic = input_fn("Initial lore topic (blank to finish): ").strip()
        if not topic:
            break
        content = input_fn("Lore content: ")
        lore.append(InitialLoreEntry(topic=topic, content=content))

    event_description = input_fn("Opening story event (blank to skip): ").strip()
    opening_event = None
    if event_description:
        event_at = datetime.fromisoformat(
            input_fn("Opening event time (ISO 8601 with timezone): ").strip()
        )
        opening_event = InitialStoryEvent(
            description=event_description, event_at=event_at
        )

    setup = NewStorySetup(
        title=title,
        premise=premise,
        genre=genre,
        tone=tone,
        setting_summary=setting,
        main_character_name=main_name,
        main_character_description=main_description,
        initial_character_facts=facts,
        initial_lore_entries=lore,
        opening_event=opening_event,
    )
    confirmation = input_fn(f"Create story '{setup.title}' in this database? [y/N]: ")
    if confirmation.strip().casefold() not in {"y", "yes"}:
        output_fn("Setup cancelled; nothing was written.")
        return None
    return workspace.initialize_story(setup)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Deterministic story domain CLI")
    parser.add_argument("--database", type=Path, default=DEFAULT_DATABASE)
    commands = parser.add_subparsers(dest="command", required=True)

    commands.add_parser("init", help="guided setup for a new story database")
    commands.add_parser("status", help="show canonical and draft status")
    reader = commands.add_parser("export", help="export committed chapters as EPUB or UTF-8 TXT (not a backup)")
    reader.add_argument("format", choices=["epub", "txt"])
    reader.add_argument("--project-id")
    reader.add_argument("--author", default="")
    reader.add_argument("--profile", choices=["reader", "plain", "preview"], default="reader")
    reader.add_argument("--include-draft", action="store_true", help="requires --profile preview")
    reader.add_argument("--cover", type=Path, help="local PNG/JPEG, EPUB only")
    reader.add_argument("--no-toc", action="store_true", help="omit visible TOC; EPUB navigation remains available")
    reader.add_argument("--no-chapter-numbers", action="store_true")
    reader.add_argument("--no-chapter-titles", action="store_true")
    backup = commands.add_parser("backup-create", help="create a native ZIP backup without overwriting files")
    backup.add_argument("output", type=Path)
    backup.add_argument("--project-id")
    restore = commands.add_parser("import-backup", help="restore a native backup as a new unselected project")
    restore.add_argument("archive", type=Path)
    restore.add_argument("--rebuild-index", action="store_true", help="explicitly rebuild using the cached local embedding model")
    restore.add_argument("--json", action="store_true")
    doctor = commands.add_parser("doctor", help="read-only project health, without repair or migration")
    doctor.add_argument("--project-id")
    doctor.add_argument("--deep", action="store_true", help="also validate snapshots and full derived index integrity")
    doctor.add_argument("--json", action="store_true", help="machine-readable health result")
    commands.add_parser(
        "schema-status", help="inspect schema version without migrating the database"
    )
    draft = commands.add_parser("draft", help="show bounded current draft context")
    draft.add_argument("--start", type=int)
    draft.add_argument("--max-characters", type=int, default=4_000)

    draft_append = commands.add_parser(
        "draft-append", help="append and autosave one writing chunk"
    )
    draft_append.add_argument("number", type=int)
    draft_append.add_argument("title")
    draft_append.add_argument("content")
    draft_append.add_argument("--summary")

    commands.add_parser(
        "draft-ready", help="explicitly mark the current draft finished"
    )
    commit = commands.add_parser("commit", help="promote a reviewed draft to canon")
    commit.add_argument("--continuity-reviewed", action="store_true")
    commit.add_argument("--accept-change", type=int, action="append", default=[])
    commit.add_argument("--reject-change", type=int, action="append", default=[])
    commands.add_parser("discard-draft", help="explicitly discard the active draft")

    create_character = commands.add_parser("character-create")
    create_character.add_argument("name")
    create_character.add_argument("--description", default="")

    get_character = commands.add_parser("character-get")
    get_character.add_argument("id", type=int)

    add_fact = commands.add_parser("fact-add")
    add_fact.add_argument("character_id", type=int)
    add_fact.add_argument("fact")

    list_facts = commands.add_parser("fact-list")
    list_facts.add_argument("character_id", type=int)

    save_chapter = commands.add_parser("chapter-save")
    save_chapter.add_argument("number", type=int)
    save_chapter.add_argument("title")
    save_chapter.add_argument("content")

    get_chapter = commands.add_parser("chapter-get")
    get_chapter.add_argument("id", type=int)
    commands.add_parser("chapter-list")

    add_event = commands.add_parser("event-add")
    add_event.add_argument("description")
    add_event.add_argument("event_at", help="ISO 8601 timestamp with timezone")
    add_event.add_argument("--chapter-id", type=int)
    add_event.add_argument("--character-id", type=int)
    commands.add_parser("timeline")

    save_relationship = commands.add_parser("relationship-save")
    save_relationship.add_argument("source_character_id", type=int)
    save_relationship.add_argument("target_character_id", type=int)
    save_relationship.add_argument("relationship_type")
    save_relationship.add_argument("--description", default="")

    get_relationship = commands.add_parser("relationship-get")
    get_relationship.add_argument("source_character_id", type=int)
    get_relationship.add_argument("target_character_id", type=int)

    create_lore = commands.add_parser("lore-create")
    create_lore.add_argument("title")
    create_lore.add_argument("content")

    search_lore = commands.add_parser("lore-search")
    search_lore.add_argument("query")

    rebuild_index = commands.add_parser("search-index-rebuild")
    rebuild_index.add_argument("--model", default=DEFAULT_EMBEDDING_MODEL)
    rebuild_index.add_argument("--project-id", help="rebuild only this registered project, without switching it")
    rebuild_index.add_argument(
        "--allow-model-download",
        action="store_true",
        help="allow the local embedding model to be downloaded if absent",
    )

    index_status = commands.add_parser("search-index-status")
    index_status.add_argument("--project-id", help="inspect only this registered project")

    semantic_search = commands.add_parser("semantic-search")
    semantic_search.add_argument("query")
    semantic_search.add_argument("--limit", type=int, default=5)
    semantic_search.add_argument(
        "--source-type",
        action="append",
        dest="source_types",
        choices=["chapter", "lore", "event", "character_fact"],
    )
    return parser


def main() -> int:
    args = build_parser().parse_args()
    if args.command == "export":
        root = os.environ.get("STORY_AGENT_PROJECTS_DIR", str(Path(__file__).resolve().parent / "data" / "projects"))
        try:
            result = ReaderExportService(root).export_story(args.format, project_id=args.project_id,
                profile=args.profile, author=args.author, include_draft=args.include_draft,
                include_toc=not args.no_toc, include_chapter_numbers=not args.no_chapter_numbers,
                include_chapter_titles=not args.no_chapter_titles, cover_path=args.cover)
            _print(result)
            return 0
        except (ExportError, DatabaseSchemaError, ValueError) as exc:
            _print({"ok": False, "error": {"code": getattr(exc, "code", "export_failed"), "message": str(exc)}})
            return 2
        except (OSError, sqlite3.Error):
            _print({"ok": False, "error": {"code": "export_unavailable", "message": "Project or export storage is unavailable."}})
            return 2
    if args.command in ("backup-create", "import-backup"):
        root = os.environ.get("STORY_AGENT_PROJECTS_DIR", str(Path(__file__).resolve().parent / "data" / "projects"))
        backups = StoryBackupService(root)
        try:
            if args.command == "backup-create":
                _print(backups.create_backup(args.output, args.project_id))
            else:
                result = backups.import_backup(args.archive, rebuild_index=args.rebuild_index)
                if args.json:
                    _print(result)
                else:
                    print("Story backup imported")
                    for label, value in (("Project ID", result["project"]["project_id"]),
                        ("Display name", result["project"]["display_name"]), ("Story title", result["story_title"]),
                        ("Chapters", result["chapters_imported"]), ("Drafts restored", result["drafts_restored"]),
                        ("Versions restored", result["versions_restored"]), ("Migration performed", result["migration_performed"]),
                        ("Semantic index", result["semantic_index_status"]), ("Health", result["health_status"])):
                        print(f"{label}: {value}")
                    print("Selection unchanged. Select the imported project explicitly to continue.")
            return 0
        except BackupError as exc:
            _print({"ok": False, "error": {"code": exc.code, "message": str(exc)}})
            return 2
        except OSError:
            _print({"ok": False, "error": {"code": "backup_io_error", "message": "Backup file cannot be accessed or already exists; no overwrite was performed."}})
            return 2
    if args.command == "doctor":
        from services.diagnostics_service import format_health
        if "--database" in sys.argv and args.project_id is None:
            diagnostics = DiagnosticsService(database_path=args.database)
        else:
            root = os.environ.get("STORY_AGENT_PROJECTS_DIR", str(Path(__file__).resolve().parent / "data" / "projects"))
            diagnostics = DiagnosticsService(root)
        result = diagnostics.get_project_health(args.project_id, deep=args.deep)
        if args.json:
            _print(result)
        else:
            print(format_health(result))
        return 2 if result["overall_status"] == "invalid" else (1 if not result["safe_to_continue"] else 0)
    if getattr(args, "project_id", None):
        registry = ProjectRegistry(os.environ.get("STORY_AGENT_PROJECTS_DIR", str(
            Path(__file__).resolve().parent / "data" / "projects")))
        args.database = registry.registered_database_path(args.project_id)

    if args.command == "schema-status":
        _print(Database(args.database).schema_status())
        return 0

    service = StoryService(Database(args.database))
    workspace = StoryWorkspaceService(service)

    if args.command == "init":
        result = run_init_wizard(workspace)
    elif args.command == "status":
        result = workspace.status()
    elif args.command == "draft":
        result = (
            workspace.get_current_draft_context()
            if args.start is None
            else workspace.get_draft_segment(args.start, args.max_characters)
        )
    elif args.command == "draft-append":
        result = workspace.append_to_draft(
            args.number, args.title, args.content, args.summary
        )
    elif args.command == "draft-ready":
        result = workspace.mark_draft_ready()
    elif args.command == "commit":
        result = workspace.commit_current_draft(
            args.accept_change,
            args.reject_change,
            continuity_reviewed=args.continuity_reviewed,
        )
    elif args.command == "discard-draft":
        result = workspace.discard_current_draft()
    elif args.command == "character-create":
        result = service.create_character(args.name, args.description)
    elif args.command == "character-get":
        result = service.get_character(args.id)
    elif args.command == "fact-add":
        result = service.add_character_fact(args.character_id, args.fact)
    elif args.command == "fact-list":
        result = service.list_character_facts(args.character_id)
    elif args.command == "chapter-save":
        result = service.save_chapter(args.number, args.title, args.content)
    elif args.command == "chapter-get":
        result = service.get_chapter(args.id)
    elif args.command == "chapter-list":
        result = service.list_chapters()
    elif args.command == "event-add":
        result = service.add_story_event(
            args.description,
            datetime.fromisoformat(args.event_at),
            args.chapter_id,
            args.character_id,
        )
    elif args.command == "timeline":
        result = service.get_timeline_events()
    elif args.command == "relationship-save":
        result = service.save_relationship(
            args.source_character_id,
            args.target_character_id,
            args.relationship_type,
            args.description,
        )
    elif args.command == "relationship-get":
        result = service.get_relationship(args.source_character_id, args.target_character_id)
    elif args.command == "lore-create":
        result = service.create_lore(args.title, args.content)
    elif args.command == "lore-search":
        result = service.search_lore(args.query)
    elif args.command == "search-index-rebuild":
        result = RetrievalService(
            service,
            FastEmbedder(args.model, allow_download=args.allow_model_download),
        ).rebuild()
    elif args.command == "search-index-status":
        result = RetrievalService(service, FastEmbedder()).status()
    else:
        result = RetrievalService(service, FastEmbedder()).search(
            args.query, args.limit, args.source_types
        )

    if result is None:
        if args.command == "init":
            return 0
        print("Not found")
        return 1
    _print(result)
    return 0


def cli() -> int:
    try:
        return main()
    except (ValueError, LookupError, RuntimeError, sqlite3.IntegrityError, DatabaseSchemaError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(cli())
