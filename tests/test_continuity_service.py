from datetime import datetime, timezone
from hashlib import sha256

import pytest
from pydantic import TypeAdapter, ValidationError

from database import Database
from services import ContinuityService, StoryClaim, StoryService


def _canonical_story(tmp_path):
    database_path = tmp_path / "story.db"
    story = StoryService(Database(database_path))
    alex = story.create_character("Alex", "A cautious archivist")
    maria = story.create_character("Maria", "The expedition leader")
    story.add_character_fact(alex.id, "Does not know: Maria stole the artifact")
    story.add_character_fact(maria.id, "Carries the brass observatory key")
    story.update_relationship(alex.id, maria.id, "distrustful", "Alex doubts Maria")
    first = story.create_chapter(1, "The Theft", "Maria takes the artifact.")
    second = story.create_chapter(2, "The Warning", "The alarm sounds.")
    story.add_story_event(
        "Maria stole the artifact",
        datetime(2040, 1, 1, 12, tzinfo=timezone.utc),
        first.id,
        maria.id,
    )
    story.add_story_event(
        "The archive alarm sounded",
        datetime(2040, 1, 1, 13, tzinfo=timezone.utc),
        second.id,
        alex.id,
    )
    story.create_lore("Moon Gates", "Moon gates open only under a full moon.")
    return story, database_path


def _claims(raw_claims: list[dict[str, object]]) -> list[StoryClaim]:
    adapter = TypeAdapter(list[StoryClaim])
    return adapter.validate_python(raw_claims)


def _codex_report(validation: dict[str, object]) -> dict[str, object]:
    """Small test fixture representing the report Codex authors from evidence."""
    issues = []
    severity_by_type = {
        "character_knows": "high",
        "relationship_is": "medium",
        "event_occurred_before": "high",
    }
    for result in validation["results"]:
        if result["status"] == "confirmed":
            continue
        classification = (
            "confirmed_contradiction"
            if result["status"] == "contradicted"
            else "insufficient_canon"
        )
        issues.append(
            {
                "severity": severity_by_type.get(result["type"], "low"),
                "classification": classification,
                "type": result["type"],
                "description": result["explanation"],
                "evidence": result["evidence"],
            }
        )
    return {
        "issues": issues,
        "summary": {
            "high": sum(item["severity"] == "high" for item in issues),
            "medium": sum(item["severity"] == "medium" for item in issues),
            "low": sum(item["severity"] == "low" for item in issues),
            "confirmed_contradictions": sum(
                item["classification"] == "confirmed_contradiction"
                for item in issues
            ),
            "likely_inconsistencies": 0,
            "unknown": sum(
                item["classification"] == "insufficient_canon"
                for item in issues
            ),
        },
    }


def test_continuity_cycle_reports_contradictions_unknown_and_fixed_draft(
    tmp_path,
) -> None:
    story, _ = _canonical_story(tmp_path)
    service = ContinuityService(story)
    contradictory_draft = (
        "Alex told his close friend Maria that he knew she stole the artifact. "
        "He claimed the archive alarm had sounded before Maria stole it. "
        "A blue raven watched from the window."
    )
    assert "knew she stole the artifact" in contradictory_draft
    validation = service.validate(
        _claims(
            [
                {
                    "type": "character_knows",
                    "character": "Alex",
                    "knowledge": "Maria stole the artifact",
                },
                {
                    "type": "relationship_is",
                    "character_a": "Alex",
                    "character_b": "Maria",
                    "relationship_type": "close friends",
                },
                {
                    "type": "event_occurred_before",
                    "earlier_event": "The archive alarm sounded",
                    "later_event": "Maria stole the artifact",
                },
                {
                    "type": "character_fact",
                    "character": "Alex",
                    "fact": "Has a blue raven",
                },
            ]
        )
    )
    report = _codex_report(validation)

    assert validation["summary"]["status_counts"] == {
        "confirmed": 0,
        "contradicted": 3,
        "unknown": 1,
    }
    assert report["summary"] == {
        "high": 2,
        "medium": 1,
        "low": 1,
        "confirmed_contradictions": 3,
        "likely_inconsistencies": 0,
        "unknown": 1,
    }
    assert report["issues"][3]["classification"] == "insufficient_canon"

    revised_draft = (
        "Alex kept his distance from Maria and admitted he still did not know "
        "who stole the artifact. Maria stole it before the archive alarm sounded."
    )
    assert "still did not know" in revised_draft
    revised = service.validate(
        _claims(
            [
                {
                    "type": "character_knows",
                    "character": "Alex",
                    "knowledge": "Maria stole the artifact",
                    "expected": False,
                },
                {
                    "type": "relationship_is",
                    "character_a": "Alex",
                    "character_b": "Maria",
                    "relationship_type": "distrustful",
                },
                {
                    "type": "event_occurred_before",
                    "earlier_event": "Maria stole the artifact",
                    "later_event": "The archive alarm sounded",
                },
            ]
        )
    )
    revised_report = _codex_report(revised)

    assert revised["summary"]["status_counts"] == {
        "confirmed": 3,
        "contradicted": 0,
        "unknown": 0,
    }
    assert revised_report["issues"] == []


def test_clean_draft_claims_have_no_continuity_issues(tmp_path) -> None:
    story, _ = _canonical_story(tmp_path)
    clean_draft = (
        "Maria carried the brass observatory key beneath the Moon Gates, which "
        "open only under a full moon."
    )
    assert "brass observatory key" in clean_draft
    assert "open only under a full moon" in clean_draft
    validation = ContinuityService(story).validate(
        _claims(
            [
                {"type": "character_exists", "character": "Maria"},
                {
                    "type": "character_fact",
                    "character": "Maria",
                    "fact": "Carries the brass observatory key",
                },
                {"type": "chapter_exists", "chapter_number": 2},
                {
                    "type": "lore_contains",
                    "query": "Moon Gates",
                    "text": "open only under a full moon",
                },
            ]
        )
    )

    assert validation["summary"]["status_counts"] == {
        "confirmed": 4,
        "contradicted": 0,
        "unknown": 0,
    }
    assert _codex_report(validation)["issues"] == []


def test_continuity_validation_does_not_change_database_state(tmp_path) -> None:
    story, database_path = _canonical_story(tmp_path)
    before = sha256(database_path.read_bytes()).hexdigest()

    result = ContinuityService(story).validate(
        _claims(
            [
                {"type": "character_exists", "character": "Alex"},
                {"type": "chapter_exists", "chapter_number": 99},
            ]
        )
    )

    after = sha256(database_path.read_bytes()).hexdigest()
    assert result["mutates_state"] is False
    assert after == before


def test_missing_or_ambiguous_canon_is_unknown_not_contradicted(tmp_path) -> None:
    story, _ = _canonical_story(tmp_path)
    chapter = story.get_chapter_by_number(1)
    story.add_story_event(
        "Maria stole the artifact",
        datetime(2040, 1, 2, tzinfo=timezone.utc),
        chapter.id,
    )
    result = ContinuityService(story).validate(
        _claims(
            [
                {"type": "character_exists", "character": "Nobody"},
                {"type": "chapter_exists", "chapter_number": 99},
                {
                    "type": "lore_contains",
                    "query": "Moon Gates",
                    "text": "are made of iron",
                },
                {
                    "type": "event_occurred_before",
                    "earlier_event": "Maria stole the artifact",
                    "later_event": "The archive alarm sounded",
                },
            ]
        )
    )

    assert {item["status"] for item in result["results"]} == {"unknown"}


def test_claim_schema_is_bounded_and_forbids_extra_fields(tmp_path) -> None:
    story, _ = _canonical_story(tmp_path)
    service = ContinuityService(story)

    with pytest.raises(ValidationError):
        service.validate(
            _claims(
                [
                    {
                        "type": "character_exists",
                        "character": "Alex",
                        "unexpected": "value",
                    }
                ]
            )
        )

    with pytest.raises(ValidationError):
        service.validate(
            _claims(
                [
                    {"type": "character_exists", "character": f"Person {index}"}
                    for index in range(31)
                ]
            )
        )
