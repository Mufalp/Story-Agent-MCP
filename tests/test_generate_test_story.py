import json
import re
import sqlite3

import pytest

from database import Database
from services import ProjectRegistry, RetrievalService, StoryService, StoryWorkspaceService
from tools.generate_test_story import GeneratorConfig, generate_story, main


class ThemeEmbedder:
    model_name = "synthetic-theme-test-v1"

    def _vector(self, text):
        words = set(re.findall(r"[a-z]+", text.casefold()))
        return [
            float(len(words & {"authority", "commander", "military", "order", "refused"})),
            float(len(words & {"artifact", "relic", "stone"})),
            float(len(words & {"water", "flooded", "deep"})),
        ]

    def embed_documents(self, texts):
        return [self._vector(text) for text in texts]

    def embed_query(self, text):
        return self._vector(text)


def _snapshot(path):
    story = StoryService(Database(path))
    workspace = StoryWorkspaceService(story)
    return {
        "metadata": workspace.get_metadata().title,
        "characters": [(item.name, item.description) for item in story.list_characters()],
        "facts": [
            (character.name, [item.fact for item in story.list_character_facts(character.id)])
            for character in story.list_characters()
        ],
        "relationships": [
            (row[0], row[1], row[2], row[3])
            for row in sqlite3.connect(path).execute(
                "SELECT source_character_id, target_character_id, relationship_type, description "
                "FROM relationships ORDER BY id"
            )
        ],
        "chapters": [(item.number, item.title, item.content, item.summary) for item in story.list_chapters()],
        "events": [(item.description, item.event_at.isoformat(), item.chapter_id, item.character_id)
                   for item in story.get_timeline_events()],
        "lore": [(item.title, item.content) for item in story.list_lore_entries()],
    }


def test_same_seed_has_equivalent_story_and_different_seed_changes_it(tmp_path):
    registry = ProjectRegistry(tmp_path / "projects")
    config = GeneratorConfig(chapters=5, characters=5, relationships=4, lore=5,
                             words_per_chapter=80, seed=42)
    first = generate_story(config, registry)
    first_path = registry.current_database_path()
    second = generate_story(config, registry)
    second_path = registry.current_database_path()
    assert first["project_id"] != second["project_id"]
    assert _snapshot(first_path) == _snapshot(second_path)

    third = generate_story(GeneratorConfig(chapters=5, characters=5, relationships=4,
                                           lore=5, words_per_chapter=80, seed=43), registry)
    assert _snapshot(first_path) != _snapshot(registry.current_database_path())
    assert third["seed"] == 43


def test_references_counts_restart_isolation_and_draft(tmp_path):
    registry = ProjectRegistry(tmp_path / "projects")
    report = generate_story(GeneratorConfig(chapters=5, characters=6, facts_per_character=2,
                                            events_per_chapter=3, relationships=8, lore=7,
                                            words_per_chapter=90, with_active_draft=True), registry)
    first_path = registry.current_database_path()
    assert report["facts"] == 12
    assert report["events"] == 15
    assert report["project"].startswith("[SYNTHETIC TEST] ")
    with sqlite3.connect(first_path) as connection:
        connection.execute("PRAGMA foreign_keys = ON")
        assert connection.execute("PRAGMA foreign_key_check").fetchall() == []
        assert connection.execute("SELECT COUNT(*) FROM chapters").fetchone()[0] == 5
        assert connection.execute("SELECT COUNT(*) FROM relationships").fetchone()[0] == 8
        assert connection.execute("SELECT COUNT(*) FROM lore_entries").fetchone()[0] == 7
        assert connection.execute("SELECT COUNT(DISTINCT min(source_character_id, target_character_id) || ':' || max(source_character_id, target_character_id)) FROM relationships").fetchone()[0] == 8
    for character in StoryService(Database(first_path)).list_characters():
        assert len(StoryService(Database(first_path)).list_character_facts(character.id)) == 2

    restarted = ProjectRegistry(tmp_path / "projects")
    restarted.select_project(report["project_id"])
    story = StoryService(Database(restarted.current_database_path()))
    draft = StoryWorkspaceService(story).get_current_draft()
    assert draft.chapter_number == 6
    assert story.get_chapter_by_number(6) is None

    other = generate_story(GeneratorConfig(chapters=2, characters=3, relationships=2,
                                           seed=99, words_per_chapter=45), restarted)
    assert other["project_id"] != report["project_id"]
    assert StoryService(Database(restarted.current_database_path())).get_chapter_by_number(5) is None
    restarted.select_project(report["project_id"])
    assert StoryService(Database(restarted.current_database_path())).get_chapter_by_number(5) is not None


@pytest.mark.parametrize("chapters", [50, 110])
def test_medium_and_large_generation(tmp_path, chapters):
    registry = ProjectRegistry(tmp_path / "projects")
    report = generate_story(GeneratorConfig(chapters=chapters, characters=15,
                                            facts_per_character=2, events_per_chapter=2,
                                            relationships=20, lore=15,
                                            words_per_chapter=60), registry)
    story = StoryService(Database(registry.current_database_path()))
    assert len(story.list_chapters()) == chapters
    assert len(story.get_timeline_events()) == chapters * 2
    assert report["chapter_words"] >= chapters * 60
    assert "Artifact_001" in story.get_chapter_by_number(3).content
    assert "Artifact_001" in story.get_chapter_by_number(17).content


def test_index_uses_existing_rebuild_and_retrieves_theme(tmp_path):
    registry = ProjectRegistry(tmp_path / "projects")
    report = generate_story(GeneratorConfig(chapters=5, characters=5, relationships=4,
                                            words_per_chapter=80, build_index=True),
                            registry, embedder=ThemeEmbedder())
    story = StoryService(Database(registry.current_database_path()))
    result = RetrievalService(story, ThemeEmbedder()).search(
        "distrust of authority", source_types=["chapter"], limit=5
    )
    assert report["semantic_index"].startswith("built (")
    assert result["results"][0]["chapter_number"] == 1
    assert "commander" in result["results"][0]["excerpt"]
    assert story.search_lore("commander's order") == []


def test_generated_baseline_supports_commit_and_undo(tmp_path):
    registry = ProjectRegistry(tmp_path / "projects")
    generate_story(GeneratorConfig(chapters=5, characters=5, relationships=4,
                                   words_per_chapter=45), registry)
    story = StoryService(Database(registry.current_database_path()))
    workspace = StoryWorkspaceService(story)
    workspace.append_to_draft(6, "New chapter", "Character_001 revisits Location_001.")
    workspace.mark_draft_ready()
    receipt = workspace.commit_current_draft([], [], continuity_reviewed=True)
    assert story.get_chapter_by_number(6) is not None
    workspace.undo_last_commit(receipt["canonical_version_id"])
    assert story.get_chapter_by_number(6) is None
    assert story.get_chapter_by_number(5) is not None


def test_bounds_duplicate_name_and_cli_registry(tmp_path, monkeypatch, capsys):
    with pytest.raises(ValueError, match="safety limit"):
        GeneratorConfig(chapters=500, words_per_chapter=3000)
    with pytest.raises(ValueError, match="unique character pairs"):
        GeneratorConfig(characters=2, relationships=2)
    registry = ProjectRegistry(tmp_path / "projects")
    config = GeneratorConfig(chapters=1, characters=2, relationships=1,
                             words_per_chapter=40, project_name="fixed")
    generate_story(config, registry)
    with pytest.raises(ValueError, match="already exists"):
        generate_story(config, registry)
    monkeypatch.setenv("STORY_AGENT_PROJECTS_DIR", str(tmp_path / "cli-projects"))
    assert main(["--chapters", "1", "--characters", "2", "--relationships", "1",
                 "--words-per-chapter", "40", "--project-name", "CLI fixture"]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["project"] == "[SYNTHETIC TEST] CLI fixture"
    assert report["project_id"].startswith("story_")
