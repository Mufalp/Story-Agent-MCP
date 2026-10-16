from datetime import datetime, timezone

import pytest

from database import Database
from mcp_server import (
    add_character_fact_result,
    add_lore_entry_result,
    add_story_event_result,
    create_character_result,
    delete_story_project_result,
    append_to_draft_result,
    commit_draft_result,
    get_current_draft_result,
    get_story_status_result,
    get_recent_canon_changes_result,
    get_story_versions_result,
    get_character,
    get_character_result,
    get_chapter_result,
    get_recent_chapters_result,
    get_relationship_result,
    get_scene_context_result,
    get_timeline_result,
    save_chapter_result,
    mark_draft_ready_result,
    replace_current_draft_result,
    search_lore_result,
    semantic_search_story_result,
    update_relationship_result,
    undo_last_commit_result,
    validate_story_claims_result,
    validate_story_change_proposal_result,
)
from services import StoryChangeProposal
from services.continuity_service import CharacterExistsClaim
from services import ProjectRegistry, StoryService


def test_mcp_draft_autosave_is_bounded_and_commit_is_explicit(tmp_path) -> None:
    service = StoryService(Database(tmp_path / "story.db"))

    first = append_to_draft_result(service, 1, "Opening", "First scene.")
    second = append_to_draft_result(service, 1, "Opening", "Second scene.")

    assert first["action"] == "autosaved"
    assert second["draft"]["content_characters"] > first["draft"]["content_characters"]
    assert service.get_chapter_by_number(1) is None
    context = get_current_draft_result(service)
    assert context["draft"]["recent_excerpt"].endswith("Second scene.")
    assert "content" not in context["draft"]
    assert get_story_status_result(service)["draft_exists"] is True

    assert commit_draft_result(service, [], [], True)["ok"] is False
    assert mark_draft_ready_result(service)["ok"] is True
    committed = commit_draft_result(service, [], [], True)
    assert committed["ok"] is True
    assert service.get_chapter_by_number(1).content == "First scene.\n\nSecond scene."


def test_mcp_draft_rewrite_reports_revision_conflict(tmp_path) -> None:
    service = StoryService(Database(tmp_path / "rewrite.db"))
    created = append_to_draft_result(service, 1, "Opening", "Original.")
    revision = created["draft"]["revision"]

    replaced = replace_current_draft_result(service, "Rewritten.", revision)
    stale = replace_current_draft_result(service, "Stale.", revision)

    assert replaced["ok"] is True
    assert replaced["canon_changed"] is False
    assert replaced["draft"]["revision"] == revision + 1
    assert stale["ok"] is False
    assert stale["error"]["code"] == "draft_revision_conflict"
    assert service.get_chapter_by_number(1) is None


def test_mcp_project_delete_returns_structured_confirmation_error(tmp_path) -> None:
    registry = ProjectRegistry(tmp_path / "projects")
    project = registry.create_project("Disposable")

    mismatch = delete_story_project_result(
        registry, project["project_id"], "Wrong", True
    )
    deleted = delete_story_project_result(
        registry, project["project_id"], "Disposable", True
    )

    assert mismatch == {
        "ok": False,
        "error": {
            "code": "confirmation_mismatch",
            "message": "Project deletion was not confirmed.",
        },
    }
    assert deleted["ok"] is True
    assert deleted["project"]["deleted"] is True


def test_mcp_version_read_and_undo_are_structured(tmp_path) -> None:
    service = StoryService(Database(tmp_path / "versions.db"))
    append_to_draft_result(service, 1, "One", "Draft text.")
    mark_draft_ready_result(service)
    commit = commit_draft_result(service, [], [], True)
    version_id = commit["canonical_version_id"]

    versions = get_story_versions_result(service)
    recent = get_recent_canon_changes_result(service)
    undone = undo_last_commit_result(service, version_id)

    assert versions["versions"][0]["version_id"] == version_id
    assert recent["changes"][0]["commit_id"] == commit["commit_id"]
    assert recent["changes"][0]["canon_revision"] == commit["canon_revision"]
    assert recent["changes"][0]["canon_delta"] == commit["canon_delta"]
    assert undone["ok"] is True
    assert undone["semantic_index"] == "rebuild_required"
    assert service.get_chapter_by_number(1) is None
    assert get_recent_canon_changes_result(service)["changes"] == []


def test_mcp_character_result_includes_description_and_facts(tmp_path) -> None:
    service = StoryService(Database(tmp_path / "story.db"))
    character = service.create_character("Mara", "A careful cartographer")
    service.add_character_fact(character.id, "Afraid of deep water")
    service.add_character_fact(character.id, "Carries a silver compass")

    result = get_character_result(service, "mara")

    assert result == {
        "found": True,
        "name": "Mara",
        "description": "A careful cartographer",
        "facts": [
            "Afraid of deep water",
            "Carries a silver compass",
        ],
    }


def test_mcp_character_result_is_structured_when_not_found(tmp_path) -> None:
    service = StoryService(Database(tmp_path / "story.db"))

    assert get_character_result(service, "Unknown") == {
        "found": False,
        "name": None,
        "description": None,
        "facts": [],
    }


def test_registered_mcp_tool_uses_configured_database(tmp_path, monkeypatch) -> None:
    database_path = tmp_path / "story.db"
    service = StoryService(Database(database_path))
    service.create_character("Orin", "A patient guide")
    monkeypatch.setenv("STORY_AGENT_DATABASE", str(database_path))
    monkeypatch.setenv("STORY_AGENT_PROJECTS_DIR", str(tmp_path / "projects"))

    result = get_character("Orin")

    assert result["found"] is True
    assert result["name"] == "Orin"


def test_mcp_chapter_results_include_content_and_handle_missing(tmp_path) -> None:
    service = StoryService(Database(tmp_path / "story.db"))
    service.create_chapter(4, "The Crossing", "Mara crossed the inlet.")

    result = get_chapter_result(service, 4)

    assert result["found"] is True
    assert result["number"] == 4
    assert result["title"] == "The Crossing"
    assert result["content"] == "Mara crossed the inlet."
    assert isinstance(result["created_at"], str)
    assert get_chapter_result(service, 5) == {
        "found": False,
        "number": 5,
        "title": None,
        "content": None,
        "created_at": None,
        "updated_at": None,
    }


def test_mcp_recent_chapters_are_structured_and_limited(tmp_path) -> None:
    service = StoryService(Database(tmp_path / "story.db"))
    service.create_chapter(1, "One", "First")
    service.create_chapter(2, "Two", "Second")
    service.create_chapter(3, "Three", "Third")

    result = get_recent_chapters_result(service, 2)

    assert result["count"] == 2
    assert [chapter["number"] for chapter in result["chapters"]] == [3, 2]


def test_mcp_timeline_is_filtered_and_uses_story_names(tmp_path) -> None:
    service = StoryService(Database(tmp_path / "story.db"))
    mara = service.create_character("Mara")
    first = service.create_chapter(1, "Arrival", "")
    second = service.create_chapter(2, "Crossing", "")
    service.add_story_event(
        "Mara arrives",
        datetime(2040, 1, 1, tzinfo=timezone.utc),
        first.id,
        mara.id,
    )
    service.add_story_event(
        "The gate closes",
        datetime(2040, 1, 2, tzinfo=timezone.utc),
        second.id,
    )

    result = get_timeline_result(service, 1, 1)

    assert result == {
        "start_chapter": 1,
        "end_chapter": 1,
        "events": [
            {
                "description": "Mara arrives",
                "event_at": "2040-01-01T00:00:00+00:00",
                "chapter_number": 1,
                "character_name": "Mara",
            }
        ],
    }


def test_mcp_lore_search_returns_canonical_entries(tmp_path) -> None:
    service = StoryService(Database(tmp_path / "story.db"))
    service.create_lore("Moon Wells", "They refill only under a full moon.")

    result = search_lore_result(service, "  MOON  ")

    assert result["query"] == "MOON"
    assert result["entries"][0]["title"] == "Moon Wells"
    assert result["entries"][0]["content"] == "They refill only under a full moon."
    assert search_lore_result(service, "missing")["entries"] == []


def test_mcp_relationship_checks_both_directions_and_missing_data(tmp_path) -> None:
    service = StoryService(Database(tmp_path / "story.db"))
    mara = service.create_character("Mara")
    orin = service.create_character("Orin")
    service.save_relationship(orin.id, mara.id, "mentor", "Teaches navigation")

    assert get_relationship_result(service, "mara", "ORIN") == {
        "found": True,
        "character_a": "Mara",
        "character_b": "Orin",
        "relationship_type": "mentor",
        "description": "Teaches navigation",
        "direction": "character_b_to_character_a",
    }
    assert get_relationship_result(service, "Mara", "Unknown")["found"] is False


def test_scene_context_combines_characters_relationship_chapters_and_timeline(
    tmp_path,
) -> None:
    service = StoryService(Database(tmp_path / "story.db"))
    mara = service.create_character("Mara", "A careful cartographer")
    orin = service.create_character("Orin", "A patient guide")
    service.add_character_fact(mara.id, "Carries a silver compass")
    service.add_character_fact(orin.id, "Knows the old roads")
    service.save_relationship(orin.id, mara.id, "mentor", "Teaches navigation")
    first = service.create_chapter(1, "Arrival", "Mara reaches the harbor.")
    second = service.create_chapter(2, "Crossing", "Orin opens the gate.")
    service.create_chapter(3, "Future", "This must not appear yet.")
    service.add_story_event(
        "Mara reaches the harbor",
        datetime(2040, 1, 1, tzinfo=timezone.utc),
        first.id,
        mara.id,
    )
    service.add_story_event(
        "Orin opens the gate",
        datetime(2040, 1, 2, tzinfo=timezone.utc),
        second.id,
        orin.id,
    )

    result = get_scene_context_result(
        service,
        ["mara", "ORIN"],
        current_chapter=2,
        recent_chapter_count=2,
    )

    assert [item["name"] for item in result["characters"]] == ["Mara", "Orin"]
    assert result["missing_characters"] == []
    assert result["relationships"] == [
        {
            "character_a": "Mara",
            "character_b": "Orin",
            "found": True,
            "relationship_type": "mentor",
            "description": "Teaches navigation",
            "description_truncated": False,
            "direction": "character_b_to_character_a",
            "missing_reason": None,
        }
    ]
    assert result["chapters"]["current_chapter_found"] is True
    assert [chapter["number"] for chapter in result["chapters"]["items"]] == [2, 1]
    assert [event["description"] for event in result["timeline"]["events"]] == [
        "Mara reaches the harbor",
        "Orin opens the gate",
    ]


def test_scene_context_marks_missing_character_relationship_and_chapter(
    tmp_path,
) -> None:
    service = StoryService(Database(tmp_path / "story.db"))
    service.create_character("Mara")

    result = get_scene_context_result(
        service,
        ["Mara", "Unknown"],
        current_chapter=5,
        recent_chapter_count=2,
    )

    assert result["missing_characters"] == ["Unknown"]
    assert result["characters"][1]["found"] is False
    assert result["relationships"][0]["found"] is False
    assert result["relationships"][0]["missing_reason"] == "character_not_found"
    assert result["chapters"]["current_chapter_found"] is False
    assert result["chapters"]["items"] == []


def test_scene_context_marks_missing_relationship_between_existing_characters(
    tmp_path,
) -> None:
    service = StoryService(Database(tmp_path / "story.db"))
    service.create_character("Mara")
    service.create_character("Orin")

    result = get_scene_context_result(
        service, ["Mara", "Orin"], recent_chapter_count=0
    )

    assert result["relationships"][0]["found"] is False
    assert result["relationships"][0]["missing_reason"] == "relationship_not_found"


def test_scene_context_searches_only_explicit_lore_queries(tmp_path) -> None:
    service = StoryService(Database(tmp_path / "story.db"))
    service.create_character("Mara")
    service.create_lore("Moon Gates", "They open only under a full moon.")

    without_lore = get_scene_context_result(
        service, ["Mara"], recent_chapter_count=0
    )
    with_lore = get_scene_context_result(
        service,
        ["Mara"],
        recent_chapter_count=0,
        lore_queries=["moon gate", "missing topic"],
    )

    assert without_lore["lore"] == []
    assert with_lore["lore"][0]["matches"][0]["title"] == "Moon Gates"
    assert with_lore["lore"][1]["matches"] == []


def test_scene_context_caps_and_marks_returned_data(tmp_path) -> None:
    service = StoryService(Database(tmp_path / "story.db"))
    mara = service.create_character("Mara", "D" * 700)
    for number in range(8):
        service.add_character_fact(mara.id, f"Fact {number} " + "F" * 350)
    chapter = service.create_chapter(1, "Arrival", "C" * 1500)
    for number in range(14):
        service.add_story_event(
            f"Event {number} " + "E" * 450,
            datetime(2040, 1, 1, 0, number, tzinfo=timezone.utc),
            chapter.id,
            mara.id,
        )
    for number in range(5):
        service.create_lore(f"Moon Gate {number}", "L" * 800)

    result = get_scene_context_result(
        service,
        ["Mara"],
        current_chapter=1,
        lore_queries=["moon gate"],
    )

    character = result["characters"][0]
    assert len(character["description"]) == 600
    assert character["description_truncated"] is True
    assert len(character["facts"]) == 6
    assert character["facts_truncated"] is True
    assert len(result["chapters"]["items"][0]["content_excerpt"]) == 1200
    assert result["chapters"]["items"][0]["content_truncated"] is True
    assert len(result["timeline"]["events"]) == 12
    assert result["timeline"]["events_truncated"] is True
    assert len(result["lore"][0]["matches"]) == 3
    assert result["lore"][0]["matches_truncated"] is True


@pytest.mark.parametrize(
    "operation",
    [
        lambda story: get_character_result(story, "   "),
        lambda story: get_chapter_result(story, 0),
        lambda story: get_recent_chapters_result(story, 0),
        lambda story: get_recent_chapters_result(story, 101),
        lambda story: get_timeline_result(story, 3, 2),
        lambda story: search_lore_result(story, "   "),
        lambda story: get_relationship_result(story, "Mara", "mara"),
        lambda story: get_scene_context_result(story, []),
        lambda story: get_scene_context_result(story, ["A", "B", "C", "D", "E"]),
        lambda story: get_scene_context_result(story, ["Mara"], current_chapter=0),
        lambda story: get_scene_context_result(
            story, ["Mara"], recent_chapter_count=4
        ),
        lambda story: get_scene_context_result(
            story, ["Mara"], lore_queries=["a", "b", "c", "d"]
        ),
    ],
)
def test_mcp_tools_validate_inputs(tmp_path, operation) -> None:
    service = StoryService(Database(tmp_path / "story.db"))

    with pytest.raises(ValueError):
        operation(service)


def test_save_chapter_write_result_is_guarded_and_structured(tmp_path) -> None:
    service = StoryService(Database(tmp_path / "story.db"))

    created = save_chapter_result(
        service, 1, "Arrival", "Mara enters the city.", "Mara arrives."
    )
    conflict = save_chapter_result(
        service, 1, "Replacement", "This must not replace the chapter."
    )
    updated = save_chapter_result(
        service,
        1,
        "Return",
        "Mara returns to the city.",
        "Mara returns.",
        allow_update=True,
    )
    invalid = save_chapter_result(service, 0, "Title", "Content")

    assert created["ok"] is True
    assert created["action"] == "created"
    assert created["chapter"]["summary"] == "Mara arrives."
    assert conflict["error"]["code"] == "chapter_exists"
    assert updated["action"] == "updated"
    assert invalid == {
        "ok": False,
        "error": {
            "code": "validation_error",
            "message": "number must be greater than zero",
            "field": "number",
        },
    }


def test_story_event_write_result_validates_references_and_duplicates(
    tmp_path,
) -> None:
    service = StoryService(Database(tmp_path / "story.db"))
    service.create_character("Mara")
    service.create_chapter(1, "Arrival", "Mara arrives.")

    created = add_story_event_result(
        service,
        "Mara arrives",
        "2040-01-01T10:00:00+00:00",
        chapter_number=1,
        character_name="mara",
    )
    duplicate = add_story_event_result(
        service,
        "Mara arrives",
        "2040-01-01T10:00:00+00:00",
        chapter_number=1,
        character_name="Mara",
    )
    missing = add_story_event_result(
        service, "Missing", "2040-01-01T10:00:00+00:00", chapter_number=2
    )
    naive = add_story_event_result(
        service, "Ambiguous", "2040-01-01T10:00:00"
    )

    assert created["action"] == "created"
    assert duplicate["action"] == "unchanged"
    assert missing["error"]["code"] == "chapter_not_found"
    assert naive["error"]["field"] == "event_at"


def test_character_fact_write_result_is_idempotent_and_requires_character(
    tmp_path,
) -> None:
    service = StoryService(Database(tmp_path / "story.db"))
    service.create_character("Mara")

    created = add_character_fact_result(
        service, "mara", "Carries a silver compass"
    )
    duplicate = add_character_fact_result(
        service, "Mara", "carries a SILVER compass"
    )
    missing = add_character_fact_result(service, "Unknown", "A fact")
    invalid = add_character_fact_result(service, "Mara", "   ")

    assert created["action"] == "created"
    assert duplicate["action"] == "unchanged"
    assert missing["error"]["code"] == "character_not_found"
    assert invalid["error"]["field"] == "fact"


def test_relationship_write_result_updates_one_canonical_pair(tmp_path) -> None:
    service = StoryService(Database(tmp_path / "story.db"))
    service.create_character("Mara")
    service.create_character("Orin")

    created = update_relationship_result(
        service, "Orin", "Mara", "stranger"
    )
    updated = update_relationship_result(
        service, "Mara", "Orin", "ally", "Trusted guide"
    )
    unchanged = update_relationship_result(
        service, "Orin", "Mara", "ally", "Trusted guide"
    )
    missing = update_relationship_result(
        service, "Mara", "Unknown", "ally"
    )
    same = update_relationship_result(service, "Mara", "mara", "self")

    assert created["action"] == "created"
    assert updated["action"] == "updated"
    assert unchanged["action"] == "unchanged"
    assert updated["relationship"]["character_a"] == "Mara"
    assert updated["relationship"]["character_b"] == "Orin"
    assert missing["error"]["code"] == "character_not_found"
    assert same["error"]["code"] == "validation_error"


def test_lore_write_result_is_idempotent_and_validated(tmp_path) -> None:
    service = StoryService(Database(tmp_path / "story.db"))

    created = add_lore_entry_result(
        service, "Moon Gates", "They open under a full moon."
    )
    duplicate = add_lore_entry_result(
        service, " moon gates ", "they open under a FULL moon."
    )
    distinct = add_lore_entry_result(
        service, "Moon Gates", "The northern gate opens at dawn."
    )
    invalid = add_lore_entry_result(service, "Moon Gates", " ")

    assert created["action"] == "created"
    assert duplicate["action"] == "unchanged"
    assert distinct["action"] == "created"
    assert invalid["error"]["field"] == "content"


def test_create_character_write_result_is_controlled(tmp_path) -> None:
    service = StoryService(Database(tmp_path / "story.db"))

    created = create_character_result(service, "Fatma", "Ayse's sister")
    duplicate = create_character_result(service, "fatma", "Ayse's sister")
    conflict = create_character_result(service, "FATMA", "Someone else")
    invalid = create_character_result(service, " ")

    assert created["action"] == "created"
    assert duplicate["action"] == "unchanged"
    assert conflict["error"]["code"] == "character_exists"
    assert invalid["error"]["field"] == "name"


def test_proposal_result_returns_structured_validation_failure(tmp_path) -> None:
    service = StoryService(Database(tmp_path / "story.db"))
    proposal = StoryChangeProposal()

    result = validate_story_change_proposal_result(service, " ", proposal)

    assert result == {
        "ok": False,
        "error": {
            "code": "validation_error",
            "message": "text must not be empty",
        },
    }


def test_story_claim_result_is_structured_and_read_only(tmp_path) -> None:
    service = StoryService(Database(tmp_path / "story.db"))
    service.create_character("Mara")

    result = validate_story_claims_result(
        service,
        [CharacterExistsClaim(type="character_exists", character="Mara")],
    )

    assert result["ok"] is True
    assert result["mutates_state"] is False
    assert result["results"][0]["status"] == "confirmed"
    assert result["results"][0]["evidence"] == ["Canonical character: Mara"]


def test_semantic_search_result_reports_unbuilt_index_without_downloading(
    tmp_path,
) -> None:
    service = StoryService(Database(tmp_path / "story.db"))
    service.create_chapter(1, "Arrival", "Mara reached the harbor.")

    result = semantic_search_story_result(service, "arrival at the coast")

    assert result["ok"] is False
    assert result["error"]["code"] == "semantic_index_missing"
    assert result["index"]["state"] == "unbuilt"
    assert result["results"] == []
    assert "rebuilt" in result["warning"]
