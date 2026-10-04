from datetime import datetime, timezone

from database import Database
from mcp_server import (
    get_character_result,
    initialize_story_result,
    story_summary_resource_result,
)
from services import (
    InitialLoreEntry,
    InitialStoryEvent,
    NewStorySetup,
    StoryService,
    StoryWorkspaceService,
)


def required_setup() -> NewStorySetup:
    return NewStorySetup(
        title="Lantern City",
        premise="A courier must relight the city's final lantern.",
        genre="Fantasy",
        tone="Hopeful",
        setting_summary="A city entering an endless winter.",
        main_character_name="Ari",
    )


def test_initialize_story_result_with_required_fields_is_immediately_readable(
    tmp_path,
) -> None:
    story = StoryService(Database(tmp_path / "required.db"))

    result = initialize_story_result(story, required_setup())

    assert result["ok"] is True
    assert result["story"]["title"] == "Lantern City"
    assert result["main_character"] == {"name": "Ari", "description": ""}
    assert result["created"] == {
        "character_facts": 0,
        "lore_entries": 0,
        "opening_event": False,
    }
    assert get_character_result(story, "Ari")["found"] is True
    assert story_summary_resource_result(story)["story"]["title"] == "Lantern City"


def test_initialize_story_result_creates_optional_foundation(tmp_path) -> None:
    story = StoryService(Database(tmp_path / "optional.db"))
    setup = required_setup().model_copy(
        update={
            "main_character_description": "A stubborn apprentice courier.",
            "initial_character_facts": ["Carries a blue lantern"],
            "initial_lore_entries": [
                InitialLoreEntry(
                    topic="Blue Flame",
                    content="It burns only while its bearer keeps a promise.",
                )
            ],
            "opening_event": InitialStoryEvent(
                description="The penultimate lantern goes dark",
                event_at=datetime(2045, 12, 1, tzinfo=timezone.utc),
            ),
        }
    )

    result = initialize_story_result(story, setup)

    assert result["ok"] is True
    assert result["created"] == {
        "character_facts": 1,
        "lore_entries": 1,
        "opening_event": True,
    }
    ari = story.get_character_by_name("Ari")
    assert ari is not None
    assert story.list_character_facts(ari.id)[0].fact == "Carries a blue lantern"
    assert story.search_lore("promise")[0].title == "Blue Flame"
    assert story.get_timeline_events()[0].description == (
        "The penultimate lantern goes dark"
    )


def test_initialize_story_result_rejects_second_initialization(tmp_path) -> None:
    story = StoryService(Database(tmp_path / "twice.db"))
    first = initialize_story_result(story, required_setup())

    second = initialize_story_result(story, required_setup())

    assert first["ok"] is True
    assert second == {
        "ok": False,
        "error": {
            "code": "story_already_initialized",
            "message": "This story database is already initialized.",
        },
    }
    assert len(story.list_characters()) == 1


def test_initialize_story_failure_rolls_back_every_canonical_insert(tmp_path) -> None:
    database = Database(tmp_path / "rollback.db")
    story = StoryService(database)
    with database.connect() as connection:
        connection.execute(
            """CREATE TRIGGER reject_initial_lore
               BEFORE INSERT ON lore_entries
               BEGIN
                   SELECT RAISE(ABORT, 'simulated lore failure');
               END"""
        )
    setup = required_setup().model_copy(
        update={
            "initial_character_facts": ["Should roll back"],
            "initial_lore_entries": [
                InitialLoreEntry(topic="Failure", content="Trigger rollback")
            ],
        }
    )

    result = initialize_story_result(story, setup)

    assert result == {
        "ok": False,
        "error": {
            "code": "story_initialization_failed",
            "message": "Story initialization failed; no changes were saved.",
        },
    }
    assert StoryWorkspaceService(story).get_metadata() is None
    assert story.list_characters() == []
    assert story.list_lore_entries() == []


def test_initialize_story_rejects_nonempty_legacy_database(tmp_path) -> None:
    story = StoryService(Database(tmp_path / "legacy.db"))
    story.create_character("Existing character")

    result = initialize_story_result(story, required_setup())

    assert result["ok"] is False
    assert result["error"]["code"] == "story_database_not_empty"
    assert [character.name for character in story.list_characters()] == [
        "Existing character"
    ]
