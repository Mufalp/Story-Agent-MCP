from datetime import datetime, timezone
from pathlib import Path
import re

import pytest

from database import Database
from main import build_parser
from services import RetrievalService, StoryService
from services.retrieval_service import chunk_text


class ConceptEmbedder:
    model_name = "test-concepts-v1"

    _concepts = (
        {"authority", "commander", "officer", "orders", "obey", "warden", "kneel"},
        {"betrayal", "betrayed", "stole", "deceived", "treachery"},
        {"artifact", "relic", "stone"},
        {"fear", "afraid", "trembled", "terrified"},
        {"moon", "lunar", "night"},
    )

    def embed_documents(self, texts):
        return [self._vector(text) for text in texts]

    def embed_query(self, text):
        return self._vector(text)

    def _vector(self, text):
        words = set(re.findall(r"[a-z]+", text.casefold()))
        return [float(len(words & concept)) for concept in self._concepts]


def _story(tmp_path: Path) -> StoryService:
    story = StoryService(Database(tmp_path / "story.db"))
    alex = story.create_character("Alex", "A reluctant cadet")
    maria = story.create_character("Maria", "Keeper of the old vault")
    story.add_character_fact(alex.id, "Trembled when officers entered the room")
    first = story.create_chapter(
        1,
        "The Commander",
        (
            "Alex avoided speaking to the commander and refused to follow the "
            "officer's orders. He watched the uniformed guards from the doorway."
        ),
        "Alex resists military commands.",
    )
    story.create_chapter(
        2,
        "The Orchard",
        "Maria rested beneath the pear trees and listened to the summer rain.",
        "A quiet afternoon in the orchard.",
    )
    story.create_chapter(
        3,
        "The Hidden Relic",
        "Maria deceived Alex and concealed the red stone beneath the floor.",
        "Maria hides a relic from Alex.",
    )
    story.create_lore(
        "The Crown Oath",
        "Every warden must kneel when the royal seal is displayed.",
    )
    story.add_story_event(
        "Alex defied the commander's orders",
        datetime(2040, 1, 2, tzinfo=timezone.utc),
        first.id,
        alex.id,
    )
    assert maria.name == "Maria"
    return story


def test_semantic_paraphrase_finds_passage_exact_lore_search_misses(tmp_path) -> None:
    story = _story(tmp_path)
    retrieval = RetrievalService(story, ConceptEmbedder())
    retrieval.rebuild()

    assert story.search_lore("Alex distrusts authority") == []
    result = retrieval.search(
        "Alex distrusts authority", source_types=["chapter"]
    )

    assert result["index"]["state"] == "ready"
    assert result["results"][0]["source_type"] == "chapter"
    assert result["results"][0]["chapter_number"] == 1
    assert result["results"][0]["metadata"]["title"] == "The Commander"
    assert result["results"][0]["metadata"]["content_hash"]
    assert any("commander" in item["excerpt"] for item in result["results"])


def test_exact_query_multiple_chapters_filters_and_limits(tmp_path) -> None:
    story = _story(tmp_path)
    retrieval = RetrievalService(story, ConceptEmbedder())
    rebuilt = retrieval.rebuild()

    exact = retrieval.search("commander", limit=1)
    lore_only = retrieval.search(
        "authority", limit=5, source_types=["lore"]
    )
    betrayal = retrieval.search(
        "betrayal over the artifact", limit=5, source_types=["chapter"]
    )

    assert rebuilt["chunk_count"] > 3
    assert len(exact["results"]) == 1
    assert lore_only["results"][0]["source_type"] == "lore"
    assert lore_only["results"][0]["metadata"]["title"] == "The Crown Oath"
    assert betrayal["results"][0]["chapter_number"] == 3


def test_empty_invalid_and_no_match_queries_are_bounded(tmp_path) -> None:
    story = _story(tmp_path)
    retrieval = RetrievalService(story, ConceptEmbedder())
    retrieval.rebuild()

    with pytest.raises(ValueError, match="query must not be empty"):
        retrieval.search("  ")
    with pytest.raises(ValueError, match="limit must be between"):
        retrieval.search("authority", limit=21)
    with pytest.raises(ValueError, match="source_types"):
        retrieval.search("authority", source_types=["relationship"])
    assert retrieval.search("quantum nebula calculus")["results"] == []


def test_index_rebuild_detects_new_content_and_replaces_derived_rows(tmp_path) -> None:
    story = _story(tmp_path)
    retrieval = RetrievalService(story, ConceptEmbedder())
    first_rebuild = retrieval.rebuild()
    second_rebuild = retrieval.rebuild()
    assert second_rebuild["chunk_count"] == first_rebuild["chunk_count"]

    story.create_chapter(
        4,
        "The Trial",
        "Alex was terrified but openly disobeyed the royal warden.",
    )
    stale = retrieval.search("fear of authority")
    assert stale["index"]["state"] == "stale"
    assert stale["results"] == []
    assert "rebuilt" in stale["warning"]

    rebuilt = retrieval.rebuild()
    updated = retrieval.search(
        "fear of authority", source_types=["chapter"]
    )
    assert rebuilt["chunk_count"] > first_rebuild["chunk_count"]
    assert updated["results"][0]["chapter_number"] == 4


def test_semantic_search_does_not_mutate_canonical_story_state(tmp_path) -> None:
    story = _story(tmp_path)
    retrieval = RetrievalService(story, ConceptEmbedder())
    retrieval.rebuild()
    chapters_before = story.list_chapters()
    events_before = story.get_timeline_events()
    lore_before = story.list_lore_entries()
    characters_before = story.list_characters()

    result = retrieval.search("older context about betrayal and the artifact")

    assert result["results"]
    assert story.list_chapters() == chapters_before
    assert story.get_timeline_events() == events_before
    assert story.list_lore_entries() == lore_before
    assert story.list_characters() == characters_before


def test_chunking_is_bounded_overlapping_and_deterministic() -> None:
    text = "\n\n".join(
        f"Paragraph {number}. " + ("word " * 80)
        for number in range(6)
    )
    first = chunk_text(text, maximum_characters=240, overlap_characters=40)
    second = chunk_text(text, maximum_characters=240, overlap_characters=40)

    assert first == second
    assert len(first) > 2
    assert all(0 < len(chunk) <= 240 for chunk in first)


def test_cli_exposes_explicit_index_management_commands() -> None:
    parser = build_parser()
    rebuild = parser.parse_args(
        ["--database", "story.db", "search-index-rebuild", "--allow-model-download"]
    )
    status = parser.parse_args(["search-index-status"])

    assert rebuild.command == "search-index-rebuild"
    assert rebuild.allow_model_download is True
    assert status.command == "search-index-status"
