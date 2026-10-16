"""Reproducible 100-chapter cache-loss recovery demonstration."""

import json
from datetime import datetime, timezone
from time import perf_counter

import pytest

from database import Database
from services import ProjectRegistry, RetrievalService, StoryService
from tools.generate_test_story import GeneratorConfig, generate_story
from .conftest import RegressionEmbedder, canon_dump
from .test_regression import assert_sources


@pytest.mark.long_story
def test_100_chapter_recovery_demonstration(tmp_path):
    registry = ProjectRegistry(tmp_path / "projects")
    report = generate_story(GeneratorConfig(
        project_name="index-recovery-100", chapters=100, characters=8,
        relationships=12, facts_per_character=2, events_per_chapter=2,
        lore=10, words_per_chapter=80, seed=42,
    ), registry)
    path = registry.registered_database_path(report["project_id"])
    story = StoryService(Database(path))
    story.add_story_event("At Oldford, Character_001 buried the red stone beneath the archive floor.",
                          datetime(2040, 1, 4, tzinfo=timezone.utc), story.get_chapter_by_number(3).id)
    retrieval = RetrievalService(story, RegressionEmbedder())
    before = canon_dump(path)
    query = "Oldford concealed ancient amulet"
    retrieval.rebuild()
    assert any(item["chapter_number"] == 3 for item in retrieval.search(query, 5)["results"])
    with story.database.connect() as connection:
        for table in ("semantic_index_manifest", "semantic_index_state", "semantic_chunks"):
            connection.execute(f"DROP TABLE {table}")
    retrieval = RetrievalService(StoryService(Database(path)), RegressionEmbedder())
    missing = retrieval.search(query, 5)
    assert missing["error"]["code"] == "semantic_index_missing"
    started = perf_counter()
    rebuilt = retrieval.rebuild()
    elapsed = perf_counter() - started
    status = retrieval.status()
    results = retrieval.search(query, 5)["results"]
    assert any(item["chapter_number"] == 3 for item in results)
    assert_sources(story, results)
    assert status["health"] == "fresh"
    assert status["indexed_canon_revision"] == status["current_canon_revision"]
    assert status["indexed_revision"] == status["canonical_revision"]
    assert canon_dump(path) == before
    print(json.dumps({"chapters": 100, "detected": missing["error"]["code"],
                      "recovered": status["health"], "chunks": rebuilt["chunk_count"],
                      "rebuild_seconds": round(elapsed, 3), "source_chapter": 3,
                      "canon_unchanged": True, "embedding_provider": "deterministic test vectors"}))
