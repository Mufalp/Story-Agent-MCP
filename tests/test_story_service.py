import sqlite3
from datetime import datetime, timezone

import pytest

from database import Database
from services import StoryService


@pytest.fixture
def service(tmp_path) -> StoryService:
    return StoryService(Database(tmp_path / "story.db"))


def test_create_retrieve_character_and_add_fact(service: StoryService) -> None:
    character = service.create_character("Mara", "A careful cartographer")
    fact = service.add_character_fact(character.id, "Afraid of deep water")

    assert service.get_character(character.id) == character
    assert fact.character_id == character.id
    assert service.list_character_facts(character.id) == [fact]
    assert service.get_character(9999) is None


def test_get_character_by_name_is_case_insensitive(service: StoryService) -> None:
    character = service.create_character("Mara", "A careful cartographer")

    assert service.get_character_by_name("mara") == character
    assert service.get_character_by_name("Unknown") is None


def test_create_character_if_new_is_idempotent_and_rejects_conflicts(
    service: StoryService,
) -> None:
    character, created = service.create_character_if_new(
        "Fatma", "Ayse's older sister"
    )
    duplicate, duplicate_created = service.create_character_if_new(
        "fatma", "Ayse's older sister"
    )

    assert created is True
    assert duplicate_created is False
    assert duplicate == character
    with pytest.raises(ValueError, match="different description"):
        service.create_character_if_new("FATMA", "A different person")


def test_create_save_retrieve_and_list_chapters(service: StoryService) -> None:
    second = service.create_chapter(2, "The Gate", "It opened.")
    first = service.save_chapter(1, "Arrival", "Mara arrived.")
    updated = service.save_chapter(2, "The Broken Gate", "It broke.")

    assert updated.id == second.id
    assert updated.created_at == second.created_at
    assert updated.title == "The Broken Gate"
    assert service.get_chapter(first.id) == first
    assert service.get_chapter_by_number(2) == updated
    assert service.get_chapter_by_number(9999) is None
    assert [chapter.number for chapter in service.list_chapters()] == [1, 2]


def test_guarded_chapter_save_prevents_accidental_overwrite(
    service: StoryService,
) -> None:
    original = service.save_chapter(
        1, "Arrival", "Mara arrived.", "Mara reaches the city.", allow_update=False
    )

    with pytest.raises(ValueError, match="already exists"):
        service.save_chapter(
            1, "Replacement", "Wrong", allow_update=False
        )

    updated = service.save_chapter(
        1,
        "A New Arrival",
        "Mara returned.",
        "Mara returns to the city.",
        allow_update=True,
    )
    assert updated.id == original.id
    assert updated.created_at == original.created_at
    assert updated.summary == "Mara returns to the city."


def test_recent_chapters_are_limited_and_newest_first(service: StoryService) -> None:
    first = service.create_chapter(1, "One", "First")
    second = service.create_chapter(2, "Two", "Second")
    third = service.create_chapter(3, "Three", "Third")

    assert service.get_recent_chapters(2) == [third, second]
    assert service.get_recent_chapters(2, up_to_number=2) == [second, first]


def test_timeline_events_are_chronological(service: StoryService) -> None:
    character = service.create_character("Mara")
    chapter = service.create_chapter(1, "Arrival", "")
    later = service.add_story_event(
        "The bell rings", datetime(2040, 1, 2, tzinfo=timezone.utc), chapter.id
    )
    earlier = service.add_story_event(
        "Mara arrives",
        datetime(2040, 1, 1, tzinfo=timezone.utc),
        chapter.id,
        character.id,
    )

    assert service.get_timeline_events() == [earlier, later]


def test_timeline_events_can_be_filtered_by_chapter(service: StoryService) -> None:
    first = service.create_chapter(1, "Arrival", "")
    second = service.create_chapter(2, "Departure", "")
    in_first = service.add_story_event(
        "Mara arrives", datetime(2040, 1, 1, tzinfo=timezone.utc), first.id
    )
    in_second = service.add_story_event(
        "Mara leaves", datetime(2040, 1, 2, tzinfo=timezone.utc), second.id
    )
    service.add_story_event(
        "Unassigned event", datetime(2040, 1, 3, tzinfo=timezone.utc)
    )

    assert service.get_timeline_events(1, 1) == [in_first]
    assert service.get_timeline_events(2) == [in_second]


def test_story_event_rejects_naive_datetime(service: StoryService) -> None:
    with pytest.raises(ValueError, match="timezone"):
        service.add_story_event("An ambiguous event", datetime(2040, 1, 1))


def test_story_event_idempotency_and_reference_validation(
    service: StoryService,
) -> None:
    mara = service.create_character("Mara")
    chapter = service.create_chapter(1, "Arrival", "Mara arrives.")
    timestamp = datetime(2040, 1, 1, tzinfo=timezone.utc)

    event, created = service.add_story_event_if_new(
        "Mara arrives", timestamp, chapter.id, mara.id
    )
    duplicate, duplicate_created = service.add_story_event_if_new(
        "Mara arrives", timestamp, chapter.id, mara.id
    )

    assert created is True
    assert duplicate_created is False
    assert duplicate == event
    with pytest.raises(LookupError, match="chapter"):
        service.add_story_event_if_new("Impossible", timestamp, 9999)


def test_relationship_is_created_then_updated(service: StoryService) -> None:
    mara = service.create_character("Mara")
    orin = service.create_character("Orin")
    original = service.save_relationship(mara.id, orin.id, "stranger")
    updated = service.save_relationship(mara.id, orin.id, "ally", "Trusted guide")

    assert updated.id == original.id
    assert updated.created_at == original.created_at
    assert updated.relationship_type == "ally"
    assert service.get_relationship(mara.id, orin.id) == updated
    assert service.get_relationship(orin.id, mara.id) is None


def test_relationship_rejects_same_character(service: StoryService) -> None:
    mara = service.create_character("Mara")
    with pytest.raises(sqlite3.IntegrityError):
        service.save_relationship(mara.id, mara.id, "self")


def test_relationship_update_treats_reverse_names_as_one_pair(
    service: StoryService,
) -> None:
    mara = service.create_character("Mara")
    orin = service.create_character("Orin")

    original, action = service.update_relationship(
        orin.id, mara.id, "stranger"
    )
    updated, update_action = service.update_relationship(
        mara.id, orin.id, "ally", "Trusted guide"
    )
    unchanged, unchanged_action = service.update_relationship(
        orin.id, mara.id, "ally", "Trusted guide"
    )

    assert action == "created"
    assert update_action == "updated"
    assert unchanged_action == "unchanged"
    assert original.id == updated.id == unchanged.id
    assert (updated.source_character_id, updated.target_character_id) == (
        mara.id,
        orin.id,
    )


def test_legacy_reverse_relationship_conflict_is_reported_without_startup_failure(
    service: StoryService,
) -> None:
    mara = service.create_character("Mara")
    orin = service.create_character("Orin")
    service.save_relationship(mara.id, orin.id, "ally")
    with service.database.connect() as connection:
        connection.execute("DROP INDEX idx_relationships_undirected_pair")
    service.save_relationship(orin.id, mara.id, "rival")

    reopened = StoryService(service.database)

    with pytest.raises(ValueError, match="conflicting relationship"):
        reopened.update_relationship(mara.id, orin.id, "friend")


def test_create_and_search_lore(service: StoryService) -> None:
    moon = service.create_lore("The Pale Moon", "It controls the northern tides.")
    tide = service.create_lore("Tidecallers", "Sailors who can hear the MOON.")
    service.create_lore("Ash Forest", "Trees grow in volcanic soil.")

    assert service.search_lore("moon") == [moon, tide]
    assert service.search_lore("northern tides") == [moon]
    assert service.search_lore("missing") == []


def test_fact_and_lore_idempotency(service: StoryService) -> None:
    mara = service.create_character("Mara")

    fact, fact_created = service.add_character_fact_if_new(
        mara.id, "Carries a silver compass"
    )
    duplicate_fact, duplicate_fact_created = service.add_character_fact_if_new(
        mara.id, "  carries a SILVER compass  "
    )
    lore, lore_created = service.create_lore_if_new(
        "Moon Gates", "They open under a full moon."
    )
    duplicate_lore, duplicate_lore_created = service.create_lore_if_new(
        " moon gates ", "they open under a FULL moon."
    )

    assert fact_created is True
    assert duplicate_fact_created is False
    assert duplicate_fact == fact
    assert lore_created is True
    assert duplicate_lore_created is False
    assert duplicate_lore == lore


def test_foreign_keys_are_enforced(service: StoryService) -> None:
    with pytest.raises(sqlite3.IntegrityError):
        service.add_character_fact(9999, "Impossible fact")


@pytest.mark.parametrize(
    ("operation", "message"),
    [
        (lambda story: story.create_character("   "), "name"),
        (lambda story: story.create_chapter(0, "Title", "Content"), "number"),
        (lambda story: story.get_chapter_by_number(0), "number"),
        (lambda story: story.get_recent_chapters(0), "count"),
        (lambda story: story.get_recent_chapters(101), "count"),
        (lambda story: story.get_recent_chapters(1, up_to_number=0), "up_to_number"),
        (lambda story: story.get_timeline_events(3, 2), "start_chapter"),
        (lambda story: story.create_lore("Title", "   "), "content"),
        (lambda story: story.search_lore("   "), "query"),
    ],
)
def test_basic_input_validation(service: StoryService, operation, message: str) -> None:
    with pytest.raises(ValueError, match=message):
        operation(service)
