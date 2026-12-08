import asyncio
import json
import os
import sys
from hashlib import sha256
from pathlib import Path

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from pydantic import AnyUrl

from database import Database
from services import StoryService


PROJECT_ROOT = Path(__file__).resolve().parents[1]


def test_stdio_server_exposes_and_runs_controlled_story_tools(tmp_path) -> None:
    database_path = tmp_path / "story.db"
    service = StoryService(Database(database_path))
    character = service.create_character("Mara", "A careful cartographer")
    service.add_character_fact(character.id, "Afraid of deep water")

    async def exercise_server() -> None:
        parameters = StdioServerParameters(
            command=sys.executable,
            args=[str(PROJECT_ROOT / "mcp_server.py")],
            cwd=PROJECT_ROOT,
            env={
                **os.environ,
                "STORY_AGENT_DATABASE": str(database_path),
                "STORY_AGENT_PROJECTS_DIR": str(tmp_path / "projects"),
            },
        )
        async with stdio_client(parameters) as (read_stream, write_stream):
            async with ClientSession(read_stream, write_stream) as session:
                initialization = await session.initialize()
                assert "one compact conversational question" in (
                    initialization.instructions or ""
                )
                tools = await session.list_tools()
                assert [tool.name for tool in tools.tools] == [
                    "get_character",
                    "get_chapter",
                    "get_recent_chapters",
                    "get_timeline",
                    "search_lore",
                    "get_relationship",
                    "get_scene_context",
                    "semantic_search_story",
                    "validate_story_claims",
                    "validate_story_change_proposal",
                    "get_story_status",
                    "get_current_draft",
                    "get_draft_segment",
                    "initialize_story",
                    "save_draft",
                    "append_to_draft",
                    "replace_current_draft",
                    "save_pending_draft_changes",
                    "mark_draft_ready",
                    "commit_draft",
                    "get_story_versions",
                    "get_recent_canon_changes",
                    "undo_last_commit",
                    "create_character",
                    "save_chapter",
                    "add_story_event",
                    "add_character_fact",
                    "update_relationship",
                    "add_lore_entry",
                    "list_story_projects",
                    "create_story_project",
                    "select_story_project",
                    "delete_story_project",
                    "get_current_story_project",
                    "get_project_health",
                    "export_story",
                ]
                assert all(
                    "read-only" in tool.description.lower()
                    for tool in tools.tools[:7]
                )
                by_name = {tool.name: tool for tool in tools.tools}
                for name in (
                    "semantic_search_story",
                    "validate_story_claims",
                    "validate_story_change_proposal",
                    "get_story_status",
                    "get_current_draft",
                    "get_draft_segment",
                    "get_story_versions",
                    "get_recent_canon_changes",
                    "list_story_projects",
                    "get_current_story_project",
                    "get_project_health",
                ):
                    assert by_name[name].annotations.readOnlyHint is True
                for name in ("undo_last_commit", "delete_story_project"):
                    assert by_name[name].annotations.readOnlyHint is False
                    assert by_name[name].annotations.destructiveHint is True
                for name in (
                    "initialize_story",
                    "save_draft",
                    "append_to_draft",
                    "replace_current_draft",
                    "save_pending_draft_changes",
                    "mark_draft_ready",
                    "commit_draft",
                    "create_character",
                    "save_chapter",
                    "add_story_event",
                    "add_character_fact",
                    "update_relationship",
                    "add_lore_entry",
                    "create_story_project",
                    "select_story_project",
                ):
                    assert by_name[name].annotations.readOnlyHint is False
                    assert by_name[name].annotations.destructiveHint is False
                initialize_tool = next(
                    tool for tool in tools.tools if tool.name == "initialize_story"
                )
                assert set(initialize_tool.inputSchema["required"]) == {
                    "title",
                    "premise",
                    "genre",
                    "tone",
                    "setting_summary",
                    "main_character_name",
                }
                assert "initial_lore" in initialize_tool.inputSchema["properties"]

                resources = await session.list_resources()
                assert [str(resource.uri) for resource in resources.resources] == [
                    "story://summary",
                    "story://characters",
                    "story://timeline",
                ]
                templates = await session.list_resource_templates()
                assert [
                    template.uriTemplate for template in templates.resourceTemplates
                ] == [
                    "story://chapter/{number}",
                    "story://character/{name}",
                    "story://exports/{project_id}/{filename}",
                ]
                prompts = await session.list_prompts()
                assert [prompt.name for prompt in prompts.prompts] == [
                    "write_next_chapter",
                    "check_draft_continuity",
                    "review_story_changes",
                ]

                database_before_reads = sha256(database_path.read_bytes()).hexdigest()
                summary_resource = await session.read_resource(
                    AnyUrl("story://summary")
                )
                chapter_resource = await session.read_resource(
                    AnyUrl("story://chapter/99")
                )
                character_resource = await session.read_resource(
                    AnyUrl("story://character/Mara")
                )
                summary_payload = json.loads(summary_resource.contents[0].text)
                chapter_payload = json.loads(chapter_resource.contents[0].text)
                character_payload = json.loads(character_resource.contents[0].text)
                assert summary_payload["counts"]["characters"] == 1
                assert chapter_payload["error"] == "chapter_not_found"
                assert character_payload["name"] == "Mara"

                workflow = await session.get_prompt(
                    "write_next_chapter",
                    {
                        "chapter_number": "2",
                        "brief": "Mara crosses the flooded causeway.",
                        "characters": "Mara",
                    },
                )
                workflow_text = workflow.messages[0].content.text
                assert "get_scene_context" in workflow_text
                assert "semantic_search_story" in workflow_text
                assert "Wait for explicit user approval" in workflow_text
                assert sha256(database_path.read_bytes()).hexdigest() == (
                    database_before_reads
                )

                result = await session.call_tool(
                    "get_character", {"name": "Mara"}
                )
                assert result.isError is False
                assert result.structuredContent == {
                    "found": True,
                    "name": "Mara",
                    "description": "A careful cartographer",
                    "facts": ["Afraid of deep water"],
                }

                scene_result = await session.call_tool(
                    "get_scene_context",
                    {
                        "characters": ["Mara", "Unknown"],
                        "recent_chapter_count": 0,
                    },
                )
                assert scene_result.isError is False
                assert scene_result.structuredContent["missing_characters"] == [
                    "Unknown"
                ]
                assert scene_result.structuredContent["characters"][0]["name"] == "Mara"

                semantic = await session.call_tool(
                    "semantic_search_story",
                    {"query": "fear of the ocean", "limit": 3},
                )
                assert semantic.isError is False
                assert semantic.structuredContent["index"]["state"] == "unbuilt"
                assert semantic.structuredContent["results"] == []

                continuity = await session.call_tool(
                    "validate_story_claims",
                    {
                        "claims": [
                            {
                                "type": "character_exists",
                                "character": "Mara",
                                "expected": True,
                            },
                            {
                                "type": "character_exists",
                                "character": "Unknown",
                                "expected": True,
                            },
                        ]
                    },
                )
                assert continuity.isError is False
                assert continuity.structuredContent["mutates_state"] is False
                assert continuity.structuredContent["summary"]["status_counts"] == {
                    "confirmed": 1,
                    "contradicted": 0,
                    "unknown": 1,
                }

                proposal = await session.call_tool(
                    "validate_story_change_proposal",
                    {
                        "text": "A mechanic named Fatma repaired the gate.",
                        "proposal": {
                            "new_characters": [
                                {
                                    "name": "Fatma",
                                    "description": "A mechanic",
                                    "confidence": "high",
                                    "evidence": "A mechanic named Fatma",
                                    "persistence_reason": (
                                        "Fatma repairs a consequential location."
                                    ),
                                }
                            ]
                        },
                    },
                )
                assert proposal.isError is False
                assert proposal.structuredContent["mutates_state"] is False
                assert proposal.structuredContent["proposal"]["new_characters"][0][
                    "status"
                ] == "ready"
                assert service.get_character_by_name("Fatma") is None

                created_character = await session.call_tool(
                    "create_character",
                    {"name": "Fatma", "description": "A mechanic"},
                )
                assert created_character.isError is False
                assert created_character.structuredContent["action"] == "created"

                saved = await session.call_tool(
                    "save_chapter",
                    {
                        "number": 1,
                        "title": "The Canteen Map",
                        "content": "Mara unfolds a map in the school canteen.",
                        "summary": "Mara maps a hidden school corridor.",
                    },
                )
                assert saved.isError is False
                assert saved.structuredContent["ok"] is True
                assert saved.structuredContent["action"] == "created"

                event = await session.call_tool(
                    "add_story_event",
                    {
                        "description": "Mara discovers the hidden corridor",
                        "event_at": "2040-01-01T12:00:00+00:00",
                        "chapter_number": 1,
                        "character_name": "Mara",
                    },
                )
                assert event.isError is False
                assert event.structuredContent["action"] == "created"

                fact = await session.call_tool(
                    "add_character_fact",
                    {
                        "character_name": "Mara",
                        "fact": "Mapped a hidden school corridor",
                    },
                )
                assert fact.isError is False
                assert fact.structuredContent["action"] == "created"

                chapter_readback = await session.call_tool(
                    "get_chapter", {"number": 1}
                )
                timeline_readback = await session.call_tool(
                    "get_timeline", {"start_chapter": 1, "end_chapter": 1}
                )
                character_readback = await session.call_tool(
                    "get_character", {"name": "Mara"}
                )

                assert chapter_readback.structuredContent["content"] == (
                    "Mara unfolds a map in the school canteen."
                )
                assert timeline_readback.structuredContent["events"][0][
                    "description"
                ] == "Mara discovers the hidden corridor"
                assert "Mapped a hidden school corridor" in (
                    character_readback.structuredContent["facts"]
                )

    asyncio.run(exercise_server())


def test_stdio_delete_rewrite_and_undo_workflow(tmp_path) -> None:
    async def exercise_server() -> None:
        parameters = StdioServerParameters(
            command=sys.executable,
            args=[str(PROJECT_ROOT / "mcp_server.py")],
            cwd=PROJECT_ROOT,
            env={
                **os.environ,
                "STORY_AGENT_PROJECTS_DIR": str(tmp_path / "projects"),
                "STORY_AGENT_DATABASE": str(tmp_path / "legacy.db"),
            },
        )
        async with stdio_client(parameters) as (read_stream, write_stream):
            async with ClientSession(read_stream, write_stream) as session:
                await session.initialize()
                created = await session.call_tool(
                    "create_story_project", {"display_name": "Disposable MCP Story"}
                )
                project_id = created.structuredContent["project"]["project_id"]
                initialized = await session.call_tool(
                    "initialize_story",
                    {
                        "title": "Disposable",
                        "premise": "A temporary integration story.",
                        "genre": "Fantasy",
                        "tone": "Quiet",
                        "setting_summary": "A temporary harbor.",
                        "main_character_name": "Mara",
                    },
                )
                assert initialized.structuredContent["ok"] is True

                autosaved = await session.call_tool(
                    "append_to_draft",
                    {
                        "chapter_number": 1,
                        "title": "Opening",
                        "content_chunk": "Mara entered the harbor.",
                    },
                )
                revision = autosaved.structuredContent["draft"]["revision"]
                rewritten = await session.call_tool(
                    "replace_current_draft",
                    {
                        "content": "Mara crossed the harbor in silence.",
                        "expected_draft_revision": revision,
                    },
                )
                assert rewritten.structuredContent["canon_changed"] is False
                before_commit = await session.call_tool("get_chapter", {"number": 1})
                assert before_commit.structuredContent["found"] is False

                await session.call_tool("mark_draft_ready", {})
                committed = await session.call_tool(
                    "commit_draft",
                    {
                        "accepted_change_ids": [],
                        "rejected_change_ids": [],
                        "continuity_reviewed": True,
                    },
                )
                version_id = committed.structuredContent["canonical_version_id"]
                versions = await session.call_tool("get_story_versions", {"limit": 5})
                assert versions.structuredContent["versions"][0]["version_id"] == version_id
                recent = await session.call_tool(
                    "get_recent_canon_changes", {"count": 3}
                )
                assert recent.structuredContent["changes"][0]["commit_id"] == (
                    committed.structuredContent["commit_id"]
                )
                assert recent.structuredContent["changes"][0]["chapter_summary"] == ""

                undone = await session.call_tool(
                    "undo_last_commit", {"expected_version_id": version_id}
                )
                assert undone.structuredContent["ok"] is True
                after_undo = await session.call_tool("get_chapter", {"number": 1})
                assert after_undo.structuredContent["found"] is False
                recent_after_undo = await session.call_tool(
                    "get_recent_canon_changes", {"count": 3}
                )
                assert recent_after_undo.structuredContent["changes"] == []

                deleted = await session.call_tool(
                    "delete_story_project",
                    {
                        "project_id": project_id,
                        "confirmation_name": "Disposable MCP Story",
                        "delete_selected": True,
                    },
                )
                assert deleted.structuredContent["project"]["deleted"] is True
                projects = await session.call_tool("list_story_projects", {})
                assert projects.structuredContent["projects"] == []

    asyncio.run(exercise_server())


def test_stdio_client_can_initialize_and_immediately_read_story(tmp_path) -> None:
    database_path = tmp_path / "chat-story.db"

    async def exercise_chat_initialization() -> None:
        parameters = StdioServerParameters(
            command=sys.executable,
            args=[str(PROJECT_ROOT / "mcp_server.py")],
            cwd=PROJECT_ROOT,
            env={
                **os.environ,
                "STORY_AGENT_DATABASE": str(database_path),
                "STORY_AGENT_PROJECTS_DIR": str(tmp_path / "projects"),
            },
        )
        async with stdio_client(parameters) as (read_stream, write_stream):
            async with ClientSession(read_stream, write_stream) as session:
                await session.initialize()
                initialized = await session.call_tool(
                    "initialize_story",
                    {
                        "title": "The Last Orchard",
                        "premise": "A gardener protects the final living tree.",
                        "genre": "Fantasy",
                        "tone": "Quiet and hopeful",
                        "setting_summary": "A city covered in ash.",
                        "main_character_name": "Nia",
                        "main_character_description": "A young gardener.",
                        "initial_character_facts": ["Can hear growing roots"],
                        "initial_lore": [
                            {
                                "topic": "Ashfall",
                                "content": "The ash has fallen for twenty years.",
                            }
                        ],
                        "opening_event": {
                            "description": "The final tree produces a green leaf",
                            "event_at": "2047-04-01T07:00:00+00:00",
                        },
                    },
                )
                assert initialized.isError is False
                assert initialized.structuredContent["ok"] is True
                assert initialized.structuredContent["story"]["title"] == (
                    "The Last Orchard"
                )

                character = await session.call_tool(
                    "get_character", {"name": "Nia"}
                )
                lore = await session.call_tool("search_lore", {"query": "ash"})
                timeline = await session.call_tool("get_timeline", {})
                assert character.structuredContent["facts"] == [
                    "Can hear growing roots"
                ]
                assert lore.structuredContent["entries"][0]["title"] == "Ashfall"
                assert timeline.structuredContent["events"][0]["description"] == (
                    "The final tree produces a green leaf"
                )

                repeated = await session.call_tool(
                    "initialize_story",
                    {
                        "title": "Replacement",
                        "premise": "Must not be stored.",
                        "genre": "Fantasy",
                        "tone": "Dark",
                        "setting_summary": "Elsewhere",
                        "main_character_name": "Other",
                    },
                )
                assert repeated.isError is False
                assert repeated.structuredContent["ok"] is False
                assert repeated.structuredContent["error"]["code"] == (
                    "story_already_initialized"
                )

    asyncio.run(exercise_chat_initialization())


def test_stdio_multi_project_chat_flow_is_isolated_and_persists_selection(
    tmp_path,
) -> None:
    projects_directory = tmp_path / "managed-projects"
    legacy_database = tmp_path / "legacy-fallback.db"

    def parameters() -> StdioServerParameters:
        return StdioServerParameters(
            command=sys.executable,
            args=[str(PROJECT_ROOT / "mcp_server.py")],
            cwd=PROJECT_ROOT,
            env={
                **os.environ,
                "STORY_AGENT_DATABASE": str(legacy_database),
                "STORY_AGENT_PROJECTS_DIR": str(projects_directory),
            },
        )

    async def exercise_multi_project_flow() -> None:
        async with stdio_client(parameters()) as (read_stream, write_stream):
            async with ClientSession(read_stream, write_stream) as session:
                await session.initialize()
                current = await session.call_tool("get_current_story_project", {})
                assert current.structuredContent == {
                    "ok": True,
                    "selected": False,
                    "project": None,
                }

                created_a = await session.call_tool(
                    "create_story_project", {"display_name": "Moon Gate"}
                )
                project_a = created_a.structuredContent["project"]
                assert project_a["selected"] is True
                assert project_a["initialized"] is False
                assert "path" not in project_a
                assert "database_filename" not in project_a
                initialized_a = await session.call_tool(
                    "initialize_story",
                    {
                        "title": "The Moon Gate",
                        "premise": "Mara must close a gate between worlds.",
                        "genre": "Fantasy",
                        "tone": "Mysterious",
                        "setting_summary": "A city under two moons.",
                        "main_character_name": "Mara",
                        "opening_event": {
                            "description": "The Moon Gate opens",
                            "event_at": "2040-01-01T00:00:00+00:00",
                        },
                    },
                )
                assert initialized_a.structuredContent["ok"] is True
                assert (
                    await session.call_tool("get_character", {"name": "Mara"})
                ).structuredContent["found"] is True

                created_b = await session.call_tool(
                    "create_story_project", {"display_name": "Sunken Bell"}
                )
                project_b = created_b.structuredContent["project"]
                assert project_b["project_id"] != project_a["project_id"]
                assert (
                    await session.call_tool("get_character", {"name": "Mara"})
                ).structuredContent["found"] is False
                initialized_b = await session.call_tool(
                    "initialize_story",
                    {
                        "title": "The Sunken Bell",
                        "premise": "Ivo searches for a bell beneath the sea.",
                        "genre": "Fantasy",
                        "tone": "Melancholic",
                        "setting_summary": "A drowned coastal kingdom.",
                        "main_character_name": "Ivo",
                    },
                )
                assert initialized_b.structuredContent["ok"] is True
                projects = await session.call_tool("list_story_projects", {})
                assert projects.structuredContent["total_count"] == 2

                unsafe = await session.call_tool(
                    "select_story_project", {"project_id": "../../outside.db"}
                )
                assert unsafe.isError is True

        # Selection is intentionally persisted in the registry across restart.
        async with stdio_client(parameters()) as (read_stream, write_stream):
            async with ClientSession(read_stream, write_stream) as session:
                await session.initialize()
                current = await session.call_tool("get_current_story_project", {})
                assert current.structuredContent["project"]["project_id"] == (
                    project_b["project_id"]
                )
                assert (
                    await session.call_tool("get_character", {"name": "Ivo"})
                ).structuredContent["found"] is True

                selected_a = await session.call_tool(
                    "select_story_project",
                    {"project_id": project_a["project_id"]},
                )
                assert selected_a.structuredContent["ok"] is True
                assert (
                    await session.call_tool("get_character", {"name": "Mara"})
                ).structuredContent["found"] is True
                assert (
                    await session.call_tool("get_character", {"name": "Ivo"})
                ).structuredContent["found"] is False
                summary = await session.read_resource(AnyUrl("story://summary"))
                assert json.loads(summary.contents[0].text)["story"]["title"] == (
                    "The Moon Gate"
                )
                repeated = await session.call_tool(
                    "initialize_story",
                    {
                        "title": "Replacement",
                        "premise": "Must be rejected.",
                        "genre": "Fantasy",
                        "tone": "Dark",
                        "setting_summary": "Elsewhere.",
                        "main_character_name": "Other",
                    },
                )
                assert repeated.structuredContent["error"]["code"] == (
                    "story_already_initialized"
                )

    asyncio.run(exercise_multi_project_flow())
