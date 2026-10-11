from datetime import datetime, timezone

import pytest

from database import Database
from main import run_init_wizard
from services import (
    InitialLoreEntry,
    InitialStoryEvent,
    NewStorySetup,
    PendingCharacterFact,
    PendingEvent,
    PendingLore,
    PendingNewCharacter,
    PendingRelationship,
    StoryService,
    StoryWorkspaceService,
    RetrievalService,
)
from services.continuity_service import CharacterExistsClaim, ContinuityService


def setup_data() -> NewStorySetup:
    return NewStorySetup(
        title="The Red Stone",
        premise="Alex must return a stolen relic before dawn.",
        genre="Fantasy",
        tone="Tense and hopeful",
        setting_summary="A city governed by a severe tribunal.",
        main_character_name="Alex",
        main_character_description="A reluctant courier.",
        initial_character_facts=["Fears the tribunal", "Fears the tribunal"],
        initial_lore_entries=[
            InitialLoreEntry(
                topic="Red Stone", content="The relic glows near a broken oath."
            )
        ],
        opening_event=InitialStoryEvent(
            description="The Red Stone is stolen",
            event_at=datetime(2040, 1, 1, tzinfo=timezone.utc),
        ),
    )


def make_workspace(path) -> tuple[StoryService, StoryWorkspaceService]:
    story = StoryService(Database(path))
    return story, StoryWorkspaceService(story)


def test_initialize_story_is_atomic_canonical_and_refuses_overwrite(tmp_path) -> None:
    story, workspace = make_workspace(tmp_path / "story.db")

    result = workspace.initialize_story(setup_data())

    assert result["story"].title == "The Red Stone"
    alex = story.get_character_by_name("Alex")
    assert alex is not None
    assert [fact.fact for fact in story.list_character_facts(alex.id)] == [
        "Fears the tribunal"
    ]
    assert story.search_lore("relic")[0].title == "Red Stone"
    assert story.get_timeline_events()[0].description == "The Red Stone is stolen"
    with pytest.raises(ValueError, match="already initialized"):
        workspace.initialize_story(setup_data())


def test_canon_revision_advances_only_for_successful_canonical_mutations(
    tmp_path,
) -> None:
    story, workspace = make_workspace(tmp_path / "revision.db")
    assert workspace.get_canon_revision() == 0

    workspace.initialize_story(setup_data())
    initialized_revision = workspace.get_canon_revision()
    assert initialized_revision == 1

    draft = workspace.append_to_draft(1, "One", "Draft text.")
    rewritten = workspace.replace_current_draft("Rewritten draft.", draft.revision)
    assert rewritten.revision == draft.revision + 1
    assert workspace.get_canon_revision() == initialized_revision

    character, created = story.create_character_if_new("Maria", "An archivist.")
    assert created is True
    assert workspace.get_canon_revision() == initialized_revision + 1
    same, created = story.create_character_if_new("Maria", "An archivist.")
    assert same.id == character.id and created is False
    assert workspace.get_canon_revision() == initialized_revision + 1


def test_setup_wizard_collects_and_persists_foundation(tmp_path) -> None:
    story, workspace = make_workspace(tmp_path / "wizard.db")
    answers = iter(
        [
            "Sea of Glass",
            "A navigator searches for a vanished island.",
            "Fantasy",
            "Wondrous",
            "An ocean of crystalline waves.",
            "Mara",
            "A careful navigator.",
            "Carries a silver compass",
            "",
            "Glass Sea",
            "The waves become solid at midnight.",
            "",
            "Mara leaves the harbor",
            "2042-03-04T08:00:00+00:00",
            "yes",
        ]
    )

    result = run_init_wizard(
        workspace, input_fn=lambda _prompt: next(answers), output_fn=lambda _text: None
    )

    assert result is not None
    assert workspace.get_metadata().title == "Sea of Glass"
    mara = story.get_character_by_name("Mara")
    assert mara is not None
    assert story.list_character_facts(mara.id)[0].fact == "Carries a silver compass"
    assert story.search_lore("midnight")


def test_cancelled_setup_wizard_writes_nothing(tmp_path) -> None:
    story, workspace = make_workspace(tmp_path / "cancel.db")
    answers = iter(
        [
            "Cancelled",
            "Premise",
            "Genre",
            "Tone",
            "Setting",
            "Alex",
            "",
            "",
            "",
            "",
            "no",
        ]
    )

    assert (
        run_init_wizard(
            workspace,
            input_fn=lambda _prompt: next(answers),
            output_fn=lambda _text: None,
        )
        is None
    )
    assert workspace.get_metadata() is None
    assert story.list_characters() == []


def test_setup_wizard_refuses_legacy_canon_before_prompting(tmp_path) -> None:
    story, workspace = make_workspace(tmp_path / "legacy.db")
    story.create_character("Existing")

    with pytest.raises(ValueError, match="new --database path"):
        run_init_wizard(
            workspace,
            input_fn=lambda _prompt: pytest.fail("wizard should not prompt"),
            output_fn=lambda _text: None,
        )


def test_three_chunk_autosave_survives_restart_without_changing_canon(tmp_path) -> None:
    path = tmp_path / "draft.db"
    story, workspace = make_workspace(path)
    workspace.initialize_story(setup_data())

    first = workspace.append_to_draft(1, "The Tribunal", "Alex entered.")
    second = workspace.append_to_draft(
        1, "The Tribunal", "The commander raised a hand."
    )
    third = workspace.append_to_draft(
        1,
        "The Tribunal",
        "Alex refused the order.",
        "Alex enters the tribunal and defies the commander.",
    )

    assert len(first.content) < len(second.content) < len(third.content)
    assert story.get_chapter_by_number(1) is None
    restarted_story, restarted = make_workspace(path)
    restored = restarted.get_current_draft()
    assert restored is not None
    assert restored.content == (
        "Alex entered.\n\nThe commander raised a hand.\n\nAlex refused the order."
    )
    context = restarted.get_current_draft_context()
    assert context["draft"]["summary_so_far"].startswith("Alex enters")
    assert restarted_story.get_chapter_by_number(1) is None


def test_save_draft_cannot_remove_previously_autosaved_text(tmp_path) -> None:
    _, workspace = make_workspace(tmp_path / "safe.db")
    workspace.append_to_draft(1, "One", "First paragraph.")

    with pytest.raises(ValueError, match="cannot replace or remove"):
        workspace.save_draft(1, "One", "Replacement")

    assert workspace.get_current_draft().content == "First paragraph."


def test_explicit_draft_rewrite_uses_revision_and_never_changes_canon(tmp_path) -> None:
    story, workspace = make_workspace(tmp_path / "rewrite.db")
    workspace.initialize_story(setup_data())
    original = workspace.append_to_draft(1, "One", "Alex spoke quietly.")

    rewritten = workspace.replace_current_draft(
        "Alex's words cut through the silent room.",
        original.revision,
        "Alex confronts the room.",
    )

    assert rewritten.content == "Alex's words cut through the silent room."
    assert rewritten.revision == original.revision + 1
    assert workspace.get_current_draft().content == rewritten.content
    assert story.get_chapter_by_number(1) is None
    assert story.search_lore("silent room") == []

    with pytest.raises(ValueError, match="draft revision conflict"):
        workspace.replace_current_draft("Stale replacement", original.revision)
    assert workspace.get_current_draft().content == rewritten.content


def test_discard_draft_never_changes_canon(tmp_path) -> None:
    story, workspace = make_workspace(tmp_path / "discard.db")
    workspace.append_to_draft(1, "One", "Temporary prose.")

    discarded = workspace.discard_current_draft()

    assert discarded.status == "discarded"
    assert workspace.get_current_draft() is None
    assert story.get_chapter_by_number(1) is None


def test_commit_promotes_only_accepted_changes_and_archives_draft(tmp_path) -> None:
    path = tmp_path / "commit.db"
    story, workspace = make_workspace(path)
    workspace.initialize_story(setup_data())
    workspace.append_to_draft(1, "Defiance", "Alex refuses the command.")
    stored = workspace.save_pending_changes(
        [
            PendingNewCharacter(
                type="new_character",
                name="Maria",
                description="A tribunal archivist.",
                evidence="Maria entered the archive.",
            ),
            PendingCharacterFact(
                type="character_fact",
                character="Alex",
                fact="Refused the commander's order",
                evidence="Alex refuses the command.",
            ),
            PendingRelationship(
                type="relationship",
                character_a="Alex",
                character_b="Maria",
                relationship_type="uneasy allies",
                description="They cooperate despite distrust.",
                evidence="They agreed to work together.",
            ),
            PendingLore(
                type="lore",
                topic="Tribunal Seal",
                content="The seal opens the restricted archive.",
                evidence="The seal opened the archive.",
            ),
            PendingEvent(
                type="event",
                description="Alex defies the commander",
                event_at=datetime(2040, 1, 2, tzinfo=timezone.utc),
                character_name="Alex",
                evidence="Alex refuses the command.",
            ),
            PendingLore(
                type="lore",
                topic="Unconfirmed Rumor",
                content="The moon is artificial.",
                evidence="Someone repeated a rumor.",
            ),
        ]
    )["changes"]
    accepted = [item["id"] for item in stored[:-1]]
    rejected = [stored[-1]["id"]]

    assert story.get_chapter_by_number(1) is None
    continuity = ContinuityService(story).validate(
        [
            CharacterExistsClaim(
                type="character_exists", character="Alex", expected=True
            )
        ]
    )
    assert continuity["mutates_state"] is False
    assert continuity["summary"]["status_counts"]["contradicted"] == 0
    workspace.mark_draft_ready()
    result = workspace.commit_current_draft(
        accepted, rejected, continuity_reviewed=True
    )

    chapter = story.get_chapter_by_number(1)
    assert chapter is not None
    assert chapter.content == "Alex refuses the command."
    maria = story.get_character_by_name("Maria")
    alex = story.get_character_by_name("Alex")
    assert maria is not None and alex is not None
    assert "Refused the commander's order" in [
        fact.fact for fact in story.list_character_facts(alex.id)
    ]
    assert story.get_relationship(alex.id, maria.id).relationship_type == "uneasy allies"
    assert story.search_lore("restricted archive")
    assert story.search_lore("artificial") == []
    assert any(
        event.description == "Alex defies the commander"
        for event in story.get_timeline_events()
    )
    assert result["canon_delta"]["new_characters"][0]["name"] == "Maria"
    assert result["canon_delta"]["character_facts"][0]["character"] == "Alex"
    assert result["canon_delta"]["relationship_changes"][0][
        "relationship_type"
    ] == "uneasy allies"
    assert result["canon_delta"]["lore_changes"][0]["topic"] == "Tribunal Seal"
    assert result["canon_delta"]["events"][0]["description"] == (
        "Alex defies the commander"
    )
    assert result["draft_status"] == "committed"
    assert workspace.get_current_draft() is None


class AlwaysMatchEmbedder:
    model_name = "always-match-v1"

    def embed_documents(self, texts):
        return [[1.0] for _ in texts]

    def embed_query(self, text):
        return [1.0]


def test_undo_last_commit_restores_full_canon_and_invalidates_search(tmp_path) -> None:
    path = tmp_path / "undo.db"
    story, workspace = make_workspace(path)
    workspace.initialize_story(setup_data())
    maria = story.create_character("Maria", "An archivist.")
    alex = story.get_character_by_name("Alex")
    story.save_relationship(alex.id, maria.id, "strangers", "They have just met.")
    workspace.append_to_draft(1, "Defiance", "Alex and Maria defy the tribunal.")
    changes = workspace.save_pending_changes(
        [
            PendingCharacterFact(
                type="character_fact",
                character="Alex",
                fact="Defied the tribunal",
                evidence="Alex defies the tribunal.",
            ),
            PendingRelationship(
                type="relationship",
                character_a="Alex",
                character_b="Maria",
                relationship_type="allies",
                description="They oppose the tribunal together.",
                evidence="Alex and Maria defy the tribunal.",
            ),
            PendingLore(
                type="lore",
                topic="Secret Tribunal Door",
                content="The hidden door opens only at midnight.",
                evidence="The hidden door opened at midnight.",
            ),
            PendingEvent(
                type="event",
                description="Alex and Maria defy the tribunal",
                event_at=datetime(2040, 1, 2, tzinfo=timezone.utc),
                character_name="Alex",
                evidence="Alex and Maria defy the tribunal.",
            ),
        ]
    )["changes"]
    workspace.mark_draft_ready()
    commit = workspace.commit_current_draft(
        [item["id"] for item in changes], [], continuity_reviewed=True
    )
    version_id = commit["canonical_version_id"]

    assert story.get_chapter_by_number(1) is not None
    assert any(fact.fact == "Defied the tribunal" for fact in story.list_character_facts(alex.id))
    assert story.get_relationship(alex.id, maria.id).relationship_type == "allies"
    assert story.search_lore("hidden door")
    assert any(
        event.description == "Alex and Maria defy the tribunal"
        for event in story.get_timeline_events()
    )
    retrieval = RetrievalService(story, AlwaysMatchEmbedder())
    retrieval.rebuild()
    assert retrieval.search("defy", source_types=["chapter"])["results"]

    versions = workspace.get_story_versions()
    assert versions["versions"][0]["version_id"] == version_id
    with pytest.raises(ValueError, match="canonical version conflict"):
        workspace.undo_last_commit(version_id + 1)
    assert story.get_chapter_by_number(1) is not None
    restored = workspace.undo_last_commit(version_id)

    assert restored["semantic_index"] == "rebuild_required"
    assert story.get_chapter_by_number(1) is None
    assert all(
        fact.fact != "Defied the tribunal"
        for fact in story.list_character_facts(alex.id)
    )
    assert story.get_relationship(alex.id, maria.id).relationship_type == "strangers"
    assert story.search_lore("hidden door") == []
    assert story.search_lore("Red Stone")
    assert all(
        event.description != "Alex and Maria defy the tribunal"
        for event in story.get_timeline_events()
    )
    search_after_undo = retrieval.search("defy", source_types=["chapter"])
    assert search_after_undo["results"] == []
    assert search_after_undo["index"]["state"] == "unbuilt"

    with pytest.raises(ValueError, match="no canonical chapter commit"):
        workspace.undo_last_commit(version_id)


def test_commit_receipts_persist_order_and_follow_undo_policy(tmp_path) -> None:
    path = tmp_path / "receipts.db"
    story, workspace = make_workspace(path)
    workspace.initialize_story(setup_data())
    maria = story.create_character("Maria", "An archivist.")
    alex = story.get_character_by_name("Alex")
    story.save_relationship(alex.id, maria.id, "strangers", "They just met.")
    baseline_revision = workspace.get_canon_revision()

    workspace.append_to_draft(
        1, "First", "Alex enters the tribunal.", "Alex enters the tribunal."
    )
    assert workspace.get_canon_revision() == baseline_revision
    workspace.mark_draft_ready()
    first = workspace.commit_current_draft([], [], continuity_reviewed=True)

    assert first["canon_revision"] == baseline_revision + 1
    assert first["chapter_number"] == 1
    assert first["chapter_summary"] == "Alex enters the tribunal."
    assert first["canon_delta"] == {
        "events": [],
        "character_facts": [],
        "relationship_changes": [],
        "lore_changes": [],
        "new_characters": [],
        "other_changes": [],
    }

    draft = workspace.append_to_draft(
        2,
        "Alliance",
        "Alex and Maria oppose the tribunal.",
        "Alex and Maria form an alliance.",
    )
    workspace.replace_current_draft(
        "Alex and Maria openly oppose the tribunal.", draft.revision
    )
    assert workspace.get_canon_revision() == first["canon_revision"]
    changes = workspace.save_pending_changes(
        [
            PendingCharacterFact(
                type="character_fact",
                character="Alex",
                fact="Openly opposed the tribunal",
                evidence="Alex openly opposes the tribunal.",
            ),
            PendingRelationship(
                type="relationship",
                character_a="Alex",
                character_b="Maria",
                relationship_type="allies",
                description="They oppose the tribunal together.",
                evidence="Alex and Maria openly oppose the tribunal.",
            ),
            PendingLore(
                type="lore",
                topic="Tribunal Curfew",
                content="C" * 1_000,
                evidence="The city gates close at midnight.",
            ),
            PendingEvent(
                type="event",
                description="Alex and Maria form an alliance",
                event_at=datetime(2040, 1, 3, tzinfo=timezone.utc),
                character_name="Alex",
                evidence="Alex and Maria openly oppose the tribunal.",
            ),
        ]
    )["changes"]
    workspace.mark_draft_ready()
    second = workspace.commit_current_draft(
        [item["id"] for item in changes], [], continuity_reviewed=True
    )

    assert second["canon_revision"] == first["canon_revision"] + 1
    assert second["canon_delta"]["events"][0]["description"] == (
        "Alex and Maria form an alliance"
    )
    assert second["canon_delta"]["character_facts"] == [
        {"character": "Alex", "fact": "Openly opposed the tribunal"}
    ]
    assert second["canon_delta"]["relationship_changes"][0]["action"] == "updated"
    assert second["canon_delta"]["lore_changes"][0]["topic"] == "Tribunal Curfew"
    assert len(second["canon_delta"]["lore_changes"][0]["content"]) == 500
    assert len(story.search_lore("Tribunal Curfew")[0].content) == 1_000

    recent = workspace.get_recent_canon_changes(2)
    assert [item["chapter_number"] for item in recent["changes"]] == [2, 1]
    assert recent["changes"][0]["commit_id"] == second["commit_id"]
    assert recent["changes"][0]["canon_delta"] == second["canon_delta"]

    workspace.append_to_draft(3, "Failure", "An unknown ghost speaks.")
    failed_change = workspace.save_pending_changes(
        [
            PendingCharacterFact(
                type="character_fact",
                character="Unknown Ghost",
                fact="Knows the hidden road",
                evidence="An unknown ghost speaks.",
            )
        ]
    )["changes"][0]
    workspace.mark_draft_ready()
    before_failed_revision = workspace.get_canon_revision()
    before_failed_receipts = workspace.get_recent_canon_changes(10)
    with pytest.raises(ValueError, match="does not exist"):
        workspace.commit_current_draft(
            [failed_change["id"]], [], continuity_reviewed=True
        )
    assert workspace.get_canon_revision() == before_failed_revision
    assert workspace.get_recent_canon_changes(10) == before_failed_receipts

    undone = workspace.undo_last_commit(second["canonical_version_id"])
    assert undone["canon_revision"] == second["canon_revision"] + 1
    active = workspace.get_recent_canon_changes(10)
    assert [item["chapter_number"] for item in active["changes"]] == [1]
    with story.database.connect() as connection:
        historical = connection.execute(
            "SELECT active, undone_at, undone_by_revision FROM canon_commits "
            "WHERE id = ?",
            (second["commit_id"],),
        ).fetchone()
    assert historical["active"] == 0
    assert historical["undone_at"] is not None
    assert historical["undone_by_revision"] == undone["canon_revision"]

    restarted_story, restarted = make_workspace(path)
    persisted = restarted.get_recent_canon_changes(10)
    assert persisted == active
    assert restarted_story.get_chapter_by_number(2) is None


def test_recent_canon_changes_count_is_bounded(tmp_path) -> None:
    _, workspace = make_workspace(tmp_path / "bounded-receipts.db")
    with pytest.raises(ValueError, match="between 1 and 20"):
        workspace.get_recent_canon_changes(21)


def test_commit_failure_rolls_back_chapter_decisions_and_changes(tmp_path) -> None:
    story, workspace = make_workspace(tmp_path / "rollback.db")
    workspace.initialize_story(setup_data())
    workspace.append_to_draft(1, "Failure", "A ghost speaks.")
    change = workspace.save_pending_changes(
        [
            PendingCharacterFact(
                type="character_fact",
                character="Unknown Ghost",
                fact="Knows the hidden road",
                evidence="A ghost speaks.",
            )
        ]
    )["changes"][0]
    workspace.mark_draft_ready()

    with pytest.raises(ValueError, match="does not exist"):
        workspace.commit_current_draft(
            [change["id"]], [], continuity_reviewed=True
        )

    assert story.get_chapter_by_number(1) is None
    assert workspace.get_current_draft().status == "ready_for_commit"
    assert workspace.list_pending_changes()[0].status == "pending"


def test_commit_requires_review_ready_state_and_all_decisions(tmp_path) -> None:
    story, workspace = make_workspace(tmp_path / "gates.db")
    workspace.initialize_story(setup_data())
    workspace.append_to_draft(1, "One", "Alex waits.")
    change = workspace.save_pending_changes(
        [
            PendingLore(
                type="lore",
                topic="Clock",
                content="It stops at dawn.",
                evidence="The clock stopped.",
            )
        ]
    )["changes"][0]

    with pytest.raises(ValueError, match="continuity_reviewed"):
        workspace.commit_current_draft([], [], continuity_reviewed=False)
    with pytest.raises(ValueError, match="marked ready"):
        workspace.commit_current_draft([], [], continuity_reviewed=True)
    workspace.mark_draft_ready()
    with pytest.raises(ValueError, match="undecided ids"):
        workspace.commit_current_draft([], [], continuity_reviewed=True)

    assert story.get_chapter_by_number(1) is None
    assert workspace.list_pending_changes()[0].id == change["id"]
