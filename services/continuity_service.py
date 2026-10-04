from typing import Annotated, Literal, TypeAlias

from pydantic import BaseModel, ConfigDict, Field

from .story_service import StoryService


ClaimStatus = Literal["confirmed", "contradicted", "unknown"]
MAX_CLAIMS = 30
MAX_EVIDENCE_ITEMS = 5
MAX_EVIDENCE_CHARACTERS = 500


class _Claim(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class CharacterExistsClaim(_Claim):
    type: Literal["character_exists"]
    character: str = Field(min_length=1, max_length=100)
    expected: bool = True


class CharacterFactClaim(_Claim):
    type: Literal["character_fact"]
    character: str = Field(min_length=1, max_length=100)
    fact: str = Field(min_length=1, max_length=1_000)
    expected: bool = True


class CharacterKnowsClaim(_Claim):
    type: Literal["character_knows"]
    character: str = Field(min_length=1, max_length=100)
    knowledge: str = Field(min_length=1, max_length=1_000)
    expected: bool = True


class RelationshipIsClaim(_Claim):
    type: Literal["relationship_is"]
    character_a: str = Field(min_length=1, max_length=100)
    character_b: str = Field(min_length=1, max_length=100)
    relationship_type: str = Field(min_length=1, max_length=100)


class EventOccurredBeforeClaim(_Claim):
    type: Literal["event_occurred_before"]
    earlier_event: str = Field(min_length=1, max_length=1_000)
    later_event: str = Field(min_length=1, max_length=1_000)


class ChapterExistsClaim(_Claim):
    type: Literal["chapter_exists"]
    chapter_number: int = Field(gt=0)
    expected: bool = True


class LoreContainsClaim(_Claim):
    type: Literal["lore_contains"]
    query: str = Field(min_length=1, max_length=200)
    text: str = Field(min_length=1, max_length=1_000)
    expected: bool = True


StoryClaim: TypeAlias = Annotated[
    CharacterExistsClaim
    | CharacterFactClaim
    | CharacterKnowsClaim
    | RelationshipIsClaim
    | EventOccurredBeforeClaim
    | ChapterExistsClaim
    | LoreContainsClaim,
    Field(discriminator="type"),
]


class StoryClaims(BaseModel):
    model_config = ConfigDict(extra="forbid")

    claims: list[StoryClaim] = Field(min_length=1, max_length=MAX_CLAIMS)


class ContinuityService:
    """Validate bounded structured claims against canon without interpreting prose."""

    def __init__(self, story_service: StoryService) -> None:
        self.story_service = story_service

    def validate(self, claims: list[StoryClaim]) -> dict[str, object]:
        bounded_claims = StoryClaims(claims=claims).claims
        results = [
            self._validate_claim(index, claim)
            for index, claim in enumerate(bounded_claims)
        ]
        counts = {status: 0 for status in ("confirmed", "contradicted", "unknown")}
        for result in results:
            counts[str(result["status"])] += 1
        return {
            "ok": True,
            "mutates_state": False,
            "summary": {"claim_count": len(results), "status_counts": counts},
            "results": results,
            "limits": {
                "claims": MAX_CLAIMS,
                "evidence_items_per_claim": MAX_EVIDENCE_ITEMS,
                "evidence_characters_per_item": MAX_EVIDENCE_CHARACTERS,
            },
        }

    def _validate_claim(self, index: int, claim: StoryClaim) -> dict[str, object]:
        if isinstance(claim, CharacterExistsClaim):
            status, explanation, evidence = self._character_exists(claim)
        elif isinstance(claim, CharacterFactClaim):
            status, explanation, evidence = self._character_fact(claim)
        elif isinstance(claim, CharacterKnowsClaim):
            status, explanation, evidence = self._character_knows(claim)
        elif isinstance(claim, RelationshipIsClaim):
            status, explanation, evidence = self._relationship_is(claim)
        elif isinstance(claim, EventOccurredBeforeClaim):
            status, explanation, evidence = self._event_occurred_before(claim)
        elif isinstance(claim, ChapterExistsClaim):
            status, explanation, evidence = self._chapter_exists(claim)
        else:
            status, explanation, evidence = self._lore_contains(claim)
        return {
            "index": index,
            "type": claim.type,
            "claim": claim.model_dump(),
            "status": status,
            "explanation": explanation,
            "evidence": self._bounded_evidence(evidence),
        }

    def _character_exists(
        self, claim: CharacterExistsClaim
    ) -> tuple[ClaimStatus, str, list[str]]:
        character = self.story_service.get_character_by_name(claim.character)
        if character is None:
            return (
                "unknown",
                "The character is not present in canon; absence is not proof that the draft is wrong.",
                [],
            )
        evidence = [f"Canonical character: {character.name}"]
        if claim.expected:
            return "confirmed", "The character exists in canon.", evidence
        return "contradicted", "The character exists in canon.", evidence

    def _character_fact(
        self, claim: CharacterFactClaim
    ) -> tuple[ClaimStatus, str, list[str]]:
        character = self.story_service.get_character_by_name(claim.character)
        if character is None:
            return "unknown", "The character is not present in canon.", []
        matching = [
            fact.fact
            for fact in self.story_service.list_character_facts(character.id)
            if self._normalize(fact.fact) == self._normalize(claim.fact)
        ]
        if not matching:
            return (
                "unknown",
                "No exact canonical fact supports or opposes this claim.",
                [],
            )
        evidence = [f"{character.name} fact: {fact}" for fact in matching]
        if claim.expected:
            return "confirmed", "An exact canonical fact supports the claim.", evidence
        return "contradicted", "An exact canonical fact opposes the claim.", evidence

    def _character_knows(
        self, claim: CharacterKnowsClaim
    ) -> tuple[ClaimStatus, str, list[str]]:
        character = self.story_service.get_character_by_name(claim.character)
        if character is None:
            return "unknown", "The character is not present in canon.", []

        target = self._normalize(claim.knowledge)
        positive: list[str] = []
        negative: list[str] = []
        for fact in self.story_service.list_character_facts(character.id):
            polarity, knowledge = self._knowledge_fact(fact.fact)
            if knowledge != target:
                continue
            (positive if polarity else negative).append(fact.fact)

        supporting = positive if claim.expected else negative
        opposing = negative if claim.expected else positive
        if supporting and opposing:
            return (
                "unknown",
                "Canon contains conflicting explicit knowledge facts.",
                [f"{character.name} fact: {fact}" for fact in supporting + opposing],
            )
        if supporting:
            return (
                "confirmed",
                "An explicit canonical knowledge fact supports the claim.",
                [f"{character.name} fact: {fact}" for fact in supporting],
            )
        if opposing:
            return (
                "contradicted",
                "An explicit canonical knowledge fact opposes the claim.",
                [f"{character.name} fact: {fact}" for fact in opposing],
            )
        return (
            "unknown",
            "Canon has no explicit matching 'Knows:' or 'Does not know:' fact.",
            [],
        )

    def _relationship_is(
        self, claim: RelationshipIsClaim
    ) -> tuple[ClaimStatus, str, list[str]]:
        if self._normalize(claim.character_a) == self._normalize(claim.character_b):
            return "unknown", "A relationship requires two different characters.", []
        first = self.story_service.get_character_by_name(claim.character_a)
        second = self.story_service.get_character_by_name(claim.character_b)
        if first is None or second is None:
            return "unknown", "One or both characters are not present in canon.", []
        relationship = self.story_service.get_relationship(first.id, second.id)
        if relationship is None:
            relationship = self.story_service.get_relationship(second.id, first.id)
        if relationship is None:
            return "unknown", "No canonical relationship is stored for this pair.", []
        evidence = [
            f"{first.name}/{second.name} relationship: "
            f"{relationship.relationship_type}"
            + (f" — {relationship.description}" if relationship.description else "")
        ]
        if self._normalize(relationship.relationship_type) == self._normalize(
            claim.relationship_type
        ):
            return "confirmed", "The canonical relationship type matches.", evidence
        return "contradicted", "The canonical relationship type differs.", evidence

    def _event_occurred_before(
        self, claim: EventOccurredBeforeClaim
    ) -> tuple[ClaimStatus, str, list[str]]:
        events = self.story_service.get_timeline_events()
        earlier = [
            event
            for event in events
            if self._normalize(event.description) == self._normalize(claim.earlier_event)
        ]
        later = [
            event
            for event in events
            if self._normalize(event.description) == self._normalize(claim.later_event)
        ]
        if len(earlier) != 1 or len(later) != 1:
            return (
                "unknown",
                "Each event description must identify exactly one canonical event.",
                [
                    f"Matches for '{claim.earlier_event}': {len(earlier)}",
                    f"Matches for '{claim.later_event}': {len(later)}",
                ],
            )
        evidence = [
            f"{earlier[0].description}: {earlier[0].event_at.isoformat()}",
            f"{later[0].description}: {later[0].event_at.isoformat()}",
        ]
        if earlier[0].event_at < later[0].event_at:
            return "confirmed", "Canonical timestamps support this ordering.", evidence
        return "contradicted", "Canonical timestamps do not support this ordering.", evidence

    def _chapter_exists(
        self, claim: ChapterExistsClaim
    ) -> tuple[ClaimStatus, str, list[str]]:
        chapter = self.story_service.get_chapter_by_number(claim.chapter_number)
        if chapter is None:
            return (
                "unknown",
                "The chapter is not present in canon; absence is not a contradiction.",
                [],
            )
        evidence = [f"Chapter {chapter.number}: {chapter.title}"]
        if claim.expected:
            return "confirmed", "The chapter exists in canon.", evidence
        return "contradicted", "The chapter exists in canon.", evidence

    def _lore_contains(
        self, claim: LoreContainsClaim
    ) -> tuple[ClaimStatus, str, list[str]]:
        needle = self._normalize(claim.text)
        matches = []
        for entry in self.story_service.search_lore(claim.query):
            if needle in self._normalize(entry.title) or needle in self._normalize(
                entry.content
            ):
                matches.append(f"Lore '{entry.title}': {entry.content}")
        if not matches:
            return (
                "unknown",
                "No literal canonical lore match was found; semantic absence is not a contradiction.",
                [],
            )
        if claim.expected:
            return "confirmed", "Canonical lore contains the requested text.", matches
        return "contradicted", "Canonical lore contains the text claimed absent.", matches

    @staticmethod
    def _normalize(value: str) -> str:
        return " ".join(value.strip().casefold().split())

    @classmethod
    def _knowledge_fact(cls, fact: str) -> tuple[bool | None, str]:
        normalized = cls._normalize(fact)
        for prefix in ("does not know:", "doesn't know:"):
            if normalized.startswith(prefix):
                return False, normalized[len(prefix) :].strip()
        if normalized.startswith("knows:"):
            return True, normalized[len("knows:") :].strip()
        return None, ""

    @staticmethod
    def _bounded_evidence(evidence: list[str]) -> list[str]:
        return [
            item[:MAX_EVIDENCE_CHARACTERS]
            for item in evidence[:MAX_EVIDENCE_ITEMS]
        ]
