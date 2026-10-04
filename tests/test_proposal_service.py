from database import Database
from services import ProposalService, StoryChangeProposal, StoryService


SCENE = (
    "A carriage struck the school gate, and Mara pulled Orin clear before it "
    "caught fire. Shaken, Orin admitted that he had betrayed Mara, ending their "
    "friendship. Mara discovered that the northern road was poisoned. A mechanic "
    "named Sela stopped the fuel leak. Sela wore a red scarf. Above the gate, an "
    "inscription revealed that Moon Gates open only for blood relatives."
)


def sample_proposal() -> StoryChangeProposal:
    return StoryChangeProposal.model_validate(
        {
            "events": [
                {
                    "description": "A carriage crashed into the school gate",
                    "confidence": "high",
                    "evidence": "A carriage struck the school gate",
                    "persistence_reason": "The crash changes the ongoing situation.",
                }
            ],
            "character_facts": [
                {
                    "character": "Mara",
                    "fact": "Discovered that the northern road was poisoned",
                    "confidence": "high",
                    "evidence": (
                        "Mara discovered that the northern road was poisoned"
                    ),
                    "persistence_reason": "This discovery affects future travel.",
                }
            ],
            "relationship_changes": [
                {
                    "character_a": "Mara",
                    "character_b": "Orin",
                    "relationship_type": "former friend",
                    "description": "Their friendship ended after Orin's betrayal",
                    "confidence": "high",
                    "evidence": (
                        "Orin admitted that he had betrayed Mara, ending their "
                        "friendship"
                    ),
                    "persistence_reason": "Their future interactions are changed.",
                }
            ],
            "new_characters": [
                {
                    "name": "Sela",
                    "description": "A mechanic who stopped the carriage fuel leak",
                    "confidence": "high",
                    "evidence": "A mechanic named Sela stopped the fuel leak",
                    "persistence_reason": "Sela takes consequential action.",
                }
            ],
            "lore_entries": [
                {
                    "topic": "Moon Gates",
                    "content": "Moon Gates open only for blood relatives.",
                    "confidence": "high",
                    "evidence": (
                        "Moon Gates open only for blood relatives"
                    ),
                    "persistence_reason": "This is a durable world rule.",
                }
            ],
        }
    )


def test_proposal_validation_is_bounded_grounded_and_non_mutating(tmp_path) -> None:
    service = StoryService(Database(tmp_path / "story.db"))
    service.create_character("Mara", "A cartographer")
    service.create_character("Orin", "A guide")
    validator = ProposalService(service)

    before = {
        "chapters": service.list_chapters(),
        "events": service.get_timeline_events(),
        "mara_facts": service.list_character_facts(
            service.get_character_by_name("Mara").id
        ),
        "sela": service.get_character_by_name("Sela"),
        "lore": service.search_lore("Moon Gates"),
    }
    result = validator.validate(SCENE, sample_proposal(), chapter_number=8)
    after = {
        "chapters": service.list_chapters(),
        "events": service.get_timeline_events(),
        "mara_facts": service.list_character_facts(
            service.get_character_by_name("Mara").id
        ),
        "sela": service.get_character_by_name("Sela"),
        "lore": service.search_lore("Moon Gates"),
    }

    assert result["mutates_state"] is False
    assert result["summary"] == {
        "candidate_count": 5,
        "status_counts": {"missing_chapter": 1, "ready": 4},
    }
    assert result["proposal"]["events"][0]["status"] == "missing_chapter"
    assert result["proposal"]["new_characters"][0]["status"] == "ready"
    assert "red scarf" not in str(result)
    assert before == after


def test_proposal_marks_unknown_repeated_and_ungrounded_items(tmp_path) -> None:
    service = StoryService(Database(tmp_path / "story.db"))
    mara = service.create_character("Mara")
    service.add_character_fact(mara.id, "Carries a silver compass")
    validator = ProposalService(service)
    proposal = StoryChangeProposal.model_validate(
        {
            "character_facts": [
                {
                    "character": "Mara",
                    "fact": "Carries a silver compass",
                    "confidence": "high",
                    "evidence": "Mara carried her silver compass",
                    "persistence_reason": "It is durable equipment.",
                },
                {
                    "character": "Unknown",
                    "fact": "Knows the northern road",
                    "confidence": "medium",
                    "evidence": "Someone knew the northern road",
                    "persistence_reason": "The knowledge may matter later.",
                },
                {
                    "character": "Mara",
                    "fact": "Can fly",
                    "confidence": "low",
                    "evidence": "This quote is absent",
                    "persistence_reason": "It would change future scenes.",
                },
            ]
        }
    )
    text = "Mara carried her silver compass. Someone knew the northern road."

    result = validator.validate(text, proposal)
    statuses = [
        item["status"] for item in result["proposal"]["character_facts"]
    ]

    assert statuses == [
        "already_canonical",
        "unknown_character",
        "needs_review",
    ]
