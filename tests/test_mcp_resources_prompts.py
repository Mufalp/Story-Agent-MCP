from datetime import datetime, timezone

from database import Database
from mcp_server import (
    check_draft_continuity_prompt,
    review_story_changes_prompt,
    story_chapter_resource_result,
    story_character_resource_result,
    story_characters_resource_result,
    story_summary_resource_result,
    story_timeline_resource_result,
    write_next_chapter_prompt,
)
from services import StoryService


def test_summary_characters_and_timeline_resources_are_bounded(tmp_path) -> None:
    story = StoryService(Database(tmp_path / "story.db"))
    character = story.create_character("Mara", "D" * 1_200)
    chapter = story.create_chapter(
        1,
        "Arrival",
        "Mara reaches the harbor.",
        "Mara begins her journey.",
    )
    for number in range(55):
        story.add_story_event(
            f"Event {number} " + "E" * 500,
            datetime(2040, 1, 1, 0, number, tzinfo=timezone.utc),
            chapter.id,
            character.id,
        )

    summary = story_summary_resource_result(story)
    characters = story_characters_resource_result(story)
    timeline = story_timeline_resource_result(story)

    assert summary["latest_chapter_number"] == 1
    assert summary["counts"]["timeline_events"] == 55
    assert len(summary["recent_events"]) == 10
    assert summary["recent_events_truncated"] is True
    assert len(characters["characters"][0]["description"]) == 1_000
    assert characters["characters"][0]["description_truncated"] is True
    assert len(timeline["events"]) == 50
    assert timeline["events"][0]["description"].startswith("Event 5")
    assert timeline["truncated"] is True


def test_parameterized_resources_bound_content_and_report_missing(tmp_path) -> None:
    story = StoryService(Database(tmp_path / "story.db"))
    character = story.create_character("Mara Vale", "A cartographer")
    for number in range(52):
        story.add_character_fact(character.id, f"Fact {number} " + "F" * 600)
    story.create_chapter(4, "The Crossing", "C" * 9_000, "A crossing")

    chapter = story_chapter_resource_result(story, 4)
    character_result = story_character_resource_result(story, "Mara%20Vale")
    missing_chapter = story_chapter_resource_result(story, 99)
    missing_character = story_character_resource_result(story, "Unknown")

    assert chapter["found"] is True
    assert len(chapter["content"]) == 8_000
    assert chapter["content_truncated"] is True
    assert character_result["name"] == "Mara Vale"
    assert len(character_result["facts"]) == 50
    assert len(character_result["facts"][0]) == 500
    assert character_result["facts_truncated"] is True
    assert missing_chapter == {
        "found": False,
        "number": 99,
        "error": "chapter_not_found",
    }
    assert missing_character == {
        "found": False,
        "requested_name": "Unknown",
        "error": "character_not_found",
    }


def test_reusable_prompts_are_declarative_and_require_approval() -> None:
    writing = write_next_chapter_prompt(
        "8", "Alex confronts Maria at the tribunal.", "Alex, Maria"
    )
    continuity = check_draft_continuity_prompt(
        "Alex trusted Maria without reservation.", "8"
    )
    review = review_story_changes_prompt(
        "Alex handed Maria the key.",
        '{"relationship_changes": []}',
    )

    assert "semantic_search_story" in writing
    assert "validate_story_claims" in writing
    assert "validate_story_change_proposal" in writing
    assert "Wait for explicit user approval" in writing
    assert "Do not modify the draft" in continuity
    assert "insufficient_canon" in continuity
    assert "do not call write tools" in continuity
    assert "explicitly approves" in review
    assert "validate_story_change_proposal" in review
