from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from .story_service import StoryService


Confidence = Literal["high", "medium", "low"]
MAX_ITEMS_PER_CATEGORY = 8
MAX_TOTAL_ITEMS = 30
MAX_SOURCE_CHARACTERS = 100_000


class ProposalItem(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    confidence: Confidence
    evidence: str = Field(min_length=1, max_length=500)
    persistence_reason: str = Field(min_length=1, max_length=300)


class EventProposal(ProposalItem):
    description: str = Field(min_length=1, max_length=1_000)


class CharacterFactProposal(ProposalItem):
    character: str = Field(min_length=1, max_length=100)
    fact: str = Field(min_length=1, max_length=1_000)


class RelationshipChangeProposal(ProposalItem):
    character_a: str = Field(min_length=1, max_length=100)
    character_b: str = Field(min_length=1, max_length=100)
    relationship_type: str = Field(min_length=1, max_length=100)
    description: str = Field(default="", max_length=2_000)


class NewCharacterProposal(ProposalItem):
    name: str = Field(min_length=1, max_length=100)
    description: str = Field(default="", max_length=600)


class LoreEntryProposal(ProposalItem):
    topic: str = Field(min_length=1, max_length=200)
    content: str = Field(min_length=1, max_length=20_000)


class KnowledgeChangeProposal(ProposalItem):
    character: str = Field(min_length=1, max_length=100)
    knowledge: str = Field(min_length=1, max_length=1_000)


class StateChangeProposal(ProposalItem):
    subject: str = Field(min_length=1, max_length=200)
    change: str = Field(min_length=1, max_length=1_000)


class StoryChangeProposal(BaseModel):
    model_config = ConfigDict(extra="forbid")

    events: list[EventProposal] = Field(
        default_factory=list, max_length=MAX_ITEMS_PER_CATEGORY
    )
    character_facts: list[CharacterFactProposal] = Field(
        default_factory=list, max_length=MAX_ITEMS_PER_CATEGORY
    )
    relationship_changes: list[RelationshipChangeProposal] = Field(
        default_factory=list, max_length=MAX_ITEMS_PER_CATEGORY
    )
    new_characters: list[NewCharacterProposal] = Field(
        default_factory=list, max_length=MAX_ITEMS_PER_CATEGORY
    )
    lore_entries: list[LoreEntryProposal] = Field(
        default_factory=list, max_length=MAX_ITEMS_PER_CATEGORY
    )
    knowledge_changes: list[KnowledgeChangeProposal] = Field(
        default_factory=list, max_length=MAX_ITEMS_PER_CATEGORY
    )
    state_changes: list[StateChangeProposal] = Field(
        default_factory=list, max_length=MAX_ITEMS_PER_CATEGORY
    )

    @model_validator(mode="after")
    def validate_total_items(self) -> "StoryChangeProposal":
        total = sum(
            len(getattr(self, field_name))
            for field_name in type(self).model_fields
        )
        if total > MAX_TOTAL_ITEMS:
            raise ValueError(
                f"proposal must contain no more than {MAX_TOTAL_ITEMS} total items"
            )
        return self


class ProposalService:
    """Validate model-authored proposals against source text and canon."""

    def __init__(self, story_service: StoryService) -> None:
        self.story_service = story_service

    def validate(
        self,
        text: str,
        proposal: StoryChangeProposal,
        chapter_number: int | None = None,
    ) -> dict[str, object]:
        if not isinstance(text, str) or not text.strip():
            raise ValueError("text must not be empty")
        if len(text) > MAX_SOURCE_CHARACTERS:
            raise ValueError(
                f"text must not exceed {MAX_SOURCE_CHARACTERS} characters"
            )
        if chapter_number is not None and chapter_number <= 0:
            raise ValueError("chapter_number must be greater than zero")

        warnings: list[str] = []
        chapter = None
        if chapter_number is not None:
            chapter = self.story_service.get_chapter_by_number(chapter_number)
            if chapter is None:
                warnings.append(
                    f"chapter {chapter_number} is not canonical yet; save it before "
                    "persisting chapter-linked events"
                )

        proposed_new_names = {
            item.name.casefold() for item in proposal.new_characters
        }
        result: dict[str, list[dict[str, object]]] = {
            "events": [],
            "character_facts": [],
            "relationship_changes": [],
            "new_characters": [],
            "lore_entries": [],
            "knowledge_changes": [],
            "state_changes": [],
        }

        for item in proposal.events:
            status, issues = self._base_status(text, item)
            if status == "ready" and chapter_number is not None and chapter is None:
                status = "missing_chapter"
                issues.append(f"chapter {chapter_number} does not exist")
            if self._event_exists(item.description, chapter_number):
                status = "already_canonical"
                issues = ["an exact canonical event already exists"]
            result["events"].append(
                self._annotate(
                    item, status, issues, "add_story_event", ["event_at"]
                )
            )

        for item in proposal.character_facts:
            status, issues = self._base_status(text, item)
            character = self.story_service.get_character_by_name(item.character)
            if character is None:
                if status == "ready":
                    status = "unknown_character"
                issues.append(
                    self._unknown_character_issue(
                        item.character, proposed_new_names
                    )
                )
            elif character is not None and self._fact_exists(character.id, item.fact):
                status = "already_canonical"
                issues = ["this character fact already exists"]
            result["character_facts"].append(
                self._annotate(item, status, issues, "add_character_fact", [])
            )

        for item in proposal.relationship_changes:
            status, issues = self._base_status(text, item)
            first = self.story_service.get_character_by_name(item.character_a)
            second = self.story_service.get_character_by_name(item.character_b)
            if item.character_a.casefold() == item.character_b.casefold():
                status = "needs_review"
                issues.append("relationship characters must be different")
            missing_names = []
            if first is None:
                missing_names.append(item.character_a)
            if second is None:
                missing_names.append(item.character_b)
            if missing_names:
                if status == "ready":
                    status = "unknown_character"
                issues.extend(
                    self._unknown_character_issue(name, proposed_new_names)
                    for name in missing_names
                )
            elif first is not None and second is not None:
                relationship = self.story_service.get_relationship(first.id, second.id)
                if relationship is None:
                    relationship = self.story_service.get_relationship(
                        second.id, first.id
                    )
                if relationship is not None and (
                    relationship.relationship_type.casefold()
                    == item.relationship_type.casefold()
                    and relationship.description.strip().casefold()
                    == item.description.strip().casefold()
                ):
                    status = "already_canonical"
                    issues = ["this relationship state already exists"]
            result["relationship_changes"].append(
                self._annotate(item, status, issues, "update_relationship", [])
            )

        for item in proposal.new_characters:
            status, issues = self._base_status(text, item)
            existing = self.story_service.get_character_by_name(item.name)
            if existing is not None:
                if existing.description.strip().casefold() == item.description.casefold():
                    status = "already_canonical"
                    issues = ["this character already exists"]
                else:
                    status = "needs_review"
                    issues.append(
                        "a character with this name exists with a different description"
                    )
            result["new_characters"].append(
                self._annotate(item, status, issues, "create_character", [])
            )

        for item in proposal.lore_entries:
            status, issues = self._base_status(text, item)
            if self._lore_exists(item.topic, item.content):
                status = "already_canonical"
                issues = ["this lore entry already exists"]
            result["lore_entries"].append(
                self._annotate(item, status, issues, "add_lore_entry", [])
            )

        for item in proposal.knowledge_changes:
            status, issues = self._base_status(text, item)
            character = self.story_service.get_character_by_name(item.character)
            if character is None:
                if status == "ready":
                    status = "unknown_character"
                issues.append(
                    self._unknown_character_issue(
                        item.character, proposed_new_names
                    )
                )
            elif character is not None and self._fact_exists(
                character.id, item.knowledge
            ):
                status = "already_canonical"
                issues = ["this knowledge is already a canonical character fact"]
            result["knowledge_changes"].append(
                self._annotate(
                    item,
                    status,
                    issues,
                    "add_character_fact",
                    ["review durable fact wording"],
                )
            )

        for item in proposal.state_changes:
            status, issues = self._base_status(text, item)
            if status == "ready":
                status = "needs_review"
                issues.append(
                    "select the appropriate domain write tool for this state change"
                )
            result["state_changes"].append(
                self._annotate(
                    item,
                    status,
                    issues,
                    None,
                    ["select domain write tool"],
                )
            )

        counts: dict[str, int] = {}
        for items in result.values():
            for item in items:
                status = str(item["status"])
                counts[status] = counts.get(status, 0) + 1

        return {
            "ok": True,
            "mutates_state": False,
            "chapter_number": chapter_number,
            "summary": {
                "candidate_count": sum(counts.values()),
                "status_counts": counts,
            },
            "proposal": result,
            "warnings": warnings,
        }

    def _base_status(
        self, text: str, item: ProposalItem
    ) -> tuple[str, list[str]]:
        if item.evidence not in text:
            return "needs_review", ["evidence is not an exact excerpt of source text"]
        return "ready", []

    def _event_exists(
        self, description: str, chapter_number: int | None
    ) -> bool:
        for event in self.story_service.get_timeline_events():
            if event.description.strip().casefold() != description.casefold():
                continue
            if chapter_number is None:
                return event.chapter_id is None
            chapter = (
                self.story_service.get_chapter(event.chapter_id)
                if event.chapter_id is not None
                else None
            )
            if chapter is not None and chapter.number == chapter_number:
                return True
        return False

    def _fact_exists(self, character_id: int, fact: str) -> bool:
        return any(
            existing.fact.strip().casefold() == fact.casefold()
            for existing in self.story_service.list_character_facts(character_id)
        )

    def _lore_exists(self, topic: str, content: str) -> bool:
        return any(
            entry.title.strip().casefold() == topic.casefold()
            and entry.content.strip().casefold() == content.casefold()
            for entry in self.story_service.search_lore(topic)
        )

    @staticmethod
    def _unknown_character_issue(
        name: str, proposed_new_names: set[str]
    ) -> str:
        if name.casefold() in proposed_new_names:
            return f"character '{name}' is proposed as new; create it first"
        return f"character '{name}' is not canonical or proposed as new"

    @staticmethod
    def _annotate(
        item: ProposalItem,
        status: str,
        issues: list[str],
        tool: str | None,
        requires: list[str],
    ) -> dict[str, object]:
        return {
            **item.model_dump(),
            "status": status,
            "issues": issues,
            "persistence": {"tool": tool, "requires": requires},
        }
