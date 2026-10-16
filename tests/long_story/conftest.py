"""Session-cached canon fixtures; every test receives its own SQLite copy."""

import hashlib
import re
import sqlite3
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from database import Database
from services import ProjectRegistry, RetrievalService, StoryService, StoryWorkspaceService
from services.workflow_service import CANONICAL_TABLE_COLUMNS
from tools.generate_test_story import GeneratorConfig, generate_story


SCALES = {"long_story_5": 5, "long_story_50": 50, "long_story_120": 120}
VALIDATED_PROJECTS = {}


class RegressionEmbedder:
    """Fixed synonym groups test retrieval plumbing without downloads or scores."""

    model_name = "long-story-regression-concepts-v1"
    concepts = (
        {"authority", "commander", "officer", "officers", "orders", "military", "refused", "rebellion"},
        {"artifact", "relic", "amulet", "stone", "concealed", "buried"},
        {"sibling", "siblings", "brother", "sister", "quarrel", "family"},
        {"magic", "sorcery", "forbidden", "prohibited", "spell"},
        {"betrayal", "betrayed", "treachery", "traitor", "political"},
        {"trust", "trusted", "allies", "loyal", "loyalty"},
        {"suspicious", "suspected", "doubt", "distrust"},
        {"enemies", "enemy", "hostile", "feud"},
        {"oldford"}, {"wartide"}, {"amberseal"}, {"violetseal"},
    )

    def _vector(self, text):
        words = set(re.findall(r"[a-z]+", text.casefold()))
        return [float(len(words & concept)) for concept in self.concepts]

    def embed_documents(self, texts):
        return [self._vector(text) for text in texts]

    def embed_query(self, text):
        return self._vector(text)


def backup_database(source, destination):
    source_uri = f"{Path(source).resolve().as_uri()}?mode=ro"
    with sqlite3.connect(source_uri, uri=True) as original, sqlite3.connect(destination) as copied:
        original.backup(copied)


def canon_dump(path):
    with sqlite3.connect(path) as connection:
        connection.row_factory = sqlite3.Row
        return {
            table: [dict(row) for row in connection.execute(f"SELECT * FROM {table} ORDER BY id")]
            for table in CANONICAL_TABLE_COLUMNS
        }


def file_digest(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


@dataclass
class StoryCase:
    name: str
    path: Path
    chapters: int
    introductions: tuple[int, ...]
    transitions: tuple[int, ...]
    seed: int

    def services(self):
        story = StoryService(Database(self.path))
        return story, StoryWorkspaceService(story), RetrievalService(story, RegressionEmbedder())


class StoryCatalog:
    def __init__(self, root):
        self.root = root
        self.cases = {}

    def get(self, name, seed=42):
        key = (name, seed)
        if key in self.cases:
            return self.cases[key]
        chapters = SCALES[name]
        registry = ProjectRegistry(self.root / f"{name}_{seed}")
        character_count = {5: 8, 50: 20, 120: 40}[chapters]
        report = generate_story(GeneratorConfig(
            project_name=f"{name}_seed{seed}", chapters=chapters,
            characters=character_count, facts_per_character=10,
            events_per_chapter=5, relationships=min(120, character_count * 3),
            lore={5: 12, 50: 35, 120: 80}[chapters], words_per_chapter=180,
            seed=seed,
        ), registry)
        path = registry.current_database_path()
        story = StoryService(Database(path))
        introductions = {5: (1, 3, 5), 50: (1, 25, 45), 120: (1, 25, 95)}[chapters]
        transitions = {5: (1, 3, 5), 50: (5, 25, 40), 120: (5, 40, 80)}[chapters]
        for number in introductions:
            character = story.create_character(f"Arrival_{number:03d}",
                                               f"An archivist introduced in chapter {number}, seed {seed}.")
            for fact in range(10):
                story.add_character_fact(character.id, f"Arrival_{number:03d} alone holds archive key {fact}.")
            story.add_character_fact(character.id, f"Arrival_{number:03d} later learned the gate code.")
            chapter = story.get_chapter_by_number(number)
            story.add_story_event(f"Arrival_{number:03d} enters the story.",
                                  datetime(2040, 1, 1, tzinfo=timezone.utc) + timedelta(days=number),
                                  chapter.id, character.id)

        first = story.get_character_by_name("Arrival_001")
        other = story.get_character_by_name("Character_001")
        for number, state, description in zip(
            transitions, ("allies", "suspicious", "enemies"),
            ("Arrival_001 trusted Character_001 at Oldford.",
             "Arrival_001 suspected Character_001 at Oldford.",
             "Arrival_001 became hostile to Character_001 at Oldford."),
        ):
            story.update_relationship(first.id, other.id, state, description)
            chapter = story.get_chapter_by_number(number)
            story.add_story_event(description,
                                  datetime(2040, 1, 1, tzinfo=timezone.utc) + timedelta(days=number, hours=20),
                                  chapter.id, first.id)
        early = story.get_chapter_by_number(2)
        story.save_chapter(2, early.title, early.content +
                           " At Oldford, Arrival_001 buried the red stone beneath the archive floor. "
                           "A brother and sister quarreled over inheritance. "
                           "The council prohibited sorcery after a traitor sold its secret plans.", early.summary)
        story.add_story_event("At Oldford, Arrival_001 buried the red stone beneath the archive floor.",
                              datetime(2040, 1, 3, 20, tzinfo=timezone.utc), early.id, first.id)
        for offset, description in enumerate((
            "At Oldford, a brother and sister quarreled over inheritance.",
            "At Oldford, the council prohibited sorcery and every spell.",
            "At Oldford, a political traitor betrayed the council's secret plans.",
        ), start=21):
            story.add_story_event(description, datetime(2040, 1, 3, offset, tzinfo=timezone.utc), early.id, first.id)
        story.add_story_event("At Oldford, Arrival_001 refused the commander's military order.",
                              datetime(2040, 1, 2, 21, tzinfo=timezone.utc),
                              story.get_chapter_by_number(1).id, first.id)
        marker = "amberseal" if seed == 42 else "violetseal"
        story.add_character_fact(other.id, f"This project's private marker is {marker}.")
        story.create_lore(f"{marker} ledger", f"Only this project's ledger records {marker}.")
        RetrievalService(story, RegressionEmbedder()).rebuild()
        case = StoryCase(name, path, chapters, introductions, transitions, seed)
        self.cases[key] = case
        with story.database.connect() as connection:
            VALIDATED_PROJECTS[f"{name}_seed{seed}"] = {
                label: connection.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
                for label, table in (
                    ("chapters", "chapters"), ("characters", "characters"),
                    ("facts", "character_facts"), ("events", "story_events"),
                    ("relationships", "relationships"), ("lore", "lore_entries"),
                )
            }
        return case


@pytest.fixture(scope="session")
def story_catalog(tmp_path_factory):
    return StoryCatalog(tmp_path_factory.mktemp("long-story-baselines"))


@pytest.fixture(params=list(SCALES), ids=list(SCALES))
def long_story(request, story_catalog, tmp_path):
    original = story_catalog.get(request.param)
    copied = tmp_path / f"{original.name}.db"
    backup_database(original.path, copied)
    # A copied DB is a new cache binding; canon copies stay byte-equivalent.
    RetrievalService(StoryService(Database(copied)), RegressionEmbedder()).rebuild()
    return StoryCase(original.name, copied, original.chapters,
                     original.introductions, original.transitions, original.seed)


@pytest.fixture
def large_story(story_catalog, tmp_path):
    original = story_catalog.get("long_story_120")
    copied = tmp_path / "long_story_120.db"
    backup_database(original.path, copied)
    RetrievalService(StoryService(Database(copied)), RegressionEmbedder()).rebuild()
    return StoryCase(original.name, copied, original.chapters,
                     original.introductions, original.transitions, original.seed)


def pytest_terminal_summary(terminalreporter, exitstatus, config):
    if not VALIDATED_PROJECTS:
        return
    terminalreporter.section("Long-story fixture validation")
    for name, counts in sorted(VALIDATED_PROJECTS.items()):
        terminalreporter.write_line(name + ": " + ", ".join(f"{value} {label}" for label, value in counts.items()))
    terminalreporter.write_line(
        "Coverage: retrieval, relationship history, bounded context, drafts, "
        "commit/undo/recommit, restart, isolation, migrations, corruption detection."
    )
