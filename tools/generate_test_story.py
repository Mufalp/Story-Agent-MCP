"""Generate bounded, reproducible synthetic canon without an LLM or network.

Run with ``python -m tools.generate_test_story --help``. The only filesystem
destination is the configured story-agent project registry.
"""

import argparse
import json
import os
import random
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from time import perf_counter

from database import Database
from services import (
    FastEmbedder,
    NewStorySetup,
    ProjectRegistry,
    RetrievalService,
    StoryService,
    StoryWorkspaceService,
)


THEMES = (
    ("distrust of authority", "refused the commander's order and openly challenged military authority"),
    ("family conflict", "argued with a relative over an inherited promise"),
    ("hidden artifact", "concealed an ancient artifact beneath the stone floor"),
    ("political rivalry", "contested a rival faction's claim to the council seat"),
    ("forbidden magic", "studied forbidden magic despite the council's warning"),
    ("betrayal", "discovered evidence that a trusted ally had betrayed the group"),
    ("loyalty", "remained loyal when the journey became dangerous"),
    ("fear of water", "hesitated at the flooded crossing, afraid of deep water"),
    ("missing person", "searched the old road for a missing companion"),
)
BASE_DATE = datetime(2040, 1, 1, tzinfo=timezone.utc)
DEFAULT_PROJECTS_DIR = os.path.join(os.path.dirname(os.path.dirname(__file__)), "data", "projects")


@dataclass(frozen=True)
class GeneratorConfig:
    chapters: int = 20
    characters: int = 12
    facts_per_character: int = 3
    events_per_chapter: int = 2
    relationships: int = 15
    lore: int = 12
    words_per_chapter: int = 250
    seed: int = 42
    project_name: str | None = None
    with_active_draft: bool = False
    build_index: bool = False

    def __post_init__(self) -> None:
        limits = {
            "chapters": (1, 500),
            "characters": (1, 200),
            "facts_per_character": (0, 30),
            "events_per_chapter": (0, 20),
            "relationships": (0, 1000),
            "lore": (0, 300),
            "words_per_chapter": (40, 3000),
        }
        for field, (minimum, maximum) in limits.items():
            value = getattr(self, field)
            if not isinstance(value, int) or isinstance(value, bool) or not minimum <= value <= maximum:
                raise ValueError(f"{field} must be between {minimum} and {maximum}")
        if self.relationships > self.characters * (self.characters - 1) // 2:
            raise ValueError("relationships exceeds the number of unique character pairs")
        if self.chapters * self.words_per_chapter > 1_000_000:
            raise ValueError("requested chapter text exceeds the 1-million-word safety limit")
        if not isinstance(self.seed, int) or isinstance(self.seed, bool) or not 0 <= self.seed <= 2**32 - 1:
            raise ValueError("seed must be an integer between 0 and 4294967295")
        if self.project_name is not None and not self.project_name.strip():
            raise ValueError("project_name must not be empty")


def _name(number: int) -> str:
    return f"Character_{number:03d}"


def _chapter_text(number: int, words: int, rng: random.Random, character_count: int) -> tuple[str, str]:
    lead = _name(4 if character_count >= 4 else 1) if number == 1 else _name(rng.randint(1, character_count))
    theme_index = 0 if number == 1 else (number - 1) % len(THEMES)
    theme, action = THEMES[theme_index]
    location = f"Location_{1 + (number - 1) % 12:03d}"
    artifact = "Artifact_001" if number in (1, 3) else f"Artifact_{1 + (number - 1) % 8:03d}"
    sentences = [
        f"At {location}, {lead} {action}.",
        f"The dispute left a trace connected to {artifact}.",
    ]
    if number == 3:
        sentences.append(f"{lead} hid {artifact} beneath the archive floor for a later discovery.")
    if number > 3 and number % 17 == 0:
        sentences.append(f"{lead} found evidence of the old hiding place of Artifact_001, first used in chapter 3.")
    current = len(" ".join(sentences).split())
    while current < words:
        other = _name(rng.randint(1, character_count))
        sentence = (
            f"{other} recorded the {theme} dispute at {location} and compared the clues "
            f"with {artifact} before the council met again."
        )
        sentences.append(sentence)
        current += len(sentence.split())
    content = " ".join(sentences)
    return content, f"{lead} faces {theme} at {location}; {artifact} remains relevant."


def generate_story(config: GeneratorConfig, registry: ProjectRegistry, *, embedder=None) -> dict[str, object]:
    """Create a *new* marked test project and fill it through domain services.

    Timestamps and generated project IDs are operational metadata; story text,
    ordering, references, and event dates are deterministic for the same config.
    """
    started = perf_counter()
    rng = random.Random(config.seed)
    display_name = config.project_name or f"seed{config.seed}-{uuid.uuid4().hex[:8]}"
    if display_name.startswith("[SYNTHETIC TEST] "):
        safe_name = display_name
    else:
        safe_name = f"[SYNTHETIC TEST] {display_name}"
    project = registry.create_project(safe_name)
    path = registry.current_database_path()
    assert path is not None  # create_project selects its new isolated database
    story = StoryService(Database(path))
    workspace = StoryWorkspaceService(story)
    workspace.initialize_story(NewStorySetup(
        title=f"Synthetic Test Story seed {config.seed}",
        premise="A deliberately synthetic chronicle for backend scale and retrieval tests.",
        genre="Test fantasy", tone="Neutral", setting_summary="Twelve locations and eight recurring artifacts.",
        main_character_name=_name(1), main_character_description="Synthetic test character 1.",
    ))

    characters = [story.get_character_by_name(_name(1))]
    for number in range(2, config.characters + 1):
        characters.append(story.create_character(_name(number), f"Synthetic test character {number}."))
    assert all(character is not None for character in characters)

    for index, character in enumerate(characters, start=1):
        for fact_number in range(config.facts_per_character):
            theme = THEMES[(index + fact_number - 1) % len(THEMES)][0]
            artifact = f"Artifact_{1 + (index + fact_number - 1) % 8:03d}"
            story.add_character_fact(character.id, f"{character.name} remembers {theme} involving {artifact}.")

    pairs = [(a, b) for a in range(config.characters) for b in range(a + 1, config.characters)]
    for pair_index, (a, b) in enumerate(rng.sample(pairs, config.relationships)):
        kind = ("allies", "siblings", "rivals", "suspicious of", "mentor/student")[pair_index % 5]
        story.save_relationship(characters[a].id, characters[b].id, kind,
                                f"{characters[a].name} and {characters[b].name} have a {kind} history.")

    lore_kinds = ("Location", "Artifact", "Faction", "World_Rule", "History")
    for index in range(config.lore):
        kind = lore_kinds[index % len(lore_kinds)]
        number = 1 + index // len(lore_kinds)
        title = f"{kind}_{number:03d}"
        theme = THEMES[index % len(THEMES)][0]
        story.create_lore(title, f"{title} is linked to {theme}. Records mention Location_{1 + index % 12:03d} and Artifact_{1 + index % 8:03d}.")

    word_total = 0
    for number in range(1, config.chapters + 1):
        content, summary = _chapter_text(number, config.words_per_chapter, rng, config.characters)
        chapter = story.create_chapter(number, f"Synthetic Chapter {number:03d}", content, summary)
        word_total += len(content.split())
        for event_number in range(config.events_per_chapter):
            actor = characters[(number + event_number - 1) % config.characters]
            if number == 3 and event_number == 0:
                description = f"{actor.name} hid Artifact_001 at Location_003."
            elif number > 3 and number % 17 == 0 and event_number == 0:
                description = f"{actor.name} discovered a clue to Artifact_001 hidden in chapter 3."
            else:
                theme = THEMES[(number + event_number - 1) % len(THEMES)][0]
                description = f"{actor.name} confronted {theme} at Location_{1 + (number - 1) % 12:03d}."
            story.add_story_event(description, BASE_DATE + timedelta(days=number, hours=event_number),
                                  chapter.id, actor.id)

    if config.with_active_draft:
        next_number = config.chapters + 1
        content, summary = _chapter_text(next_number, max(40, min(config.words_per_chapter, 150)), rng, config.characters)
        workspace.append_to_draft(next_number, f"Synthetic Chapter {next_number:03d}", content, summary)

    index_state = "not built"
    if config.build_index:
        result = RetrievalService(story, embedder or FastEmbedder()).rebuild()
        index_state = f"built ({result['chunk_count']} chunks)"

    return {
        "project_id": project["project_id"], "project": safe_name, "seed": config.seed,
        "chapters": config.chapters, "characters": config.characters,
        "facts": config.characters * config.facts_per_character,
        "relationships": config.relationships,
        "events": config.chapters * config.events_per_chapter,
        "lore_entries": config.lore, "chapter_words": word_total,
        "active_draft": config.with_active_draft, "semantic_index": index_state,
        "mode": "direct-fixture", "generation_seconds": round(perf_counter() - started, 3),
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Create a new disposable synthetic story project")
    parser.add_argument("--project-name", help="display name; automatically marked as synthetic test data")
    parser.add_argument("--chapters", type=int, default=20)
    parser.add_argument("--characters", type=int, default=12)
    parser.add_argument("--facts-per-character", type=int, default=3)
    parser.add_argument("--events-per-chapter", type=int, default=2)
    parser.add_argument("--relationships", type=int, default=15)
    parser.add_argument("--lore", type=int, default=12)
    parser.add_argument("--words-per-chapter", type=int, default=250)
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--with-active-draft", action="store_true")
    parser.add_argument("--build-index", action="store_true", help="use the existing locally cached embedding model")
    args = parser.parse_args(argv)
    try:
        config = GeneratorConfig(**vars(args))
    except ValueError as exc:
        parser.error(str(exc))
    registry = ProjectRegistry(os.environ.get("STORY_AGENT_PROJECTS_DIR", DEFAULT_PROJECTS_DIR))
    report = generate_story(config, registry)
    print(json.dumps(report, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
