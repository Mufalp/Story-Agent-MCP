"""Fast guards for correctness bugs exposed by the long-story suite."""

import pytest

from database import Database
from services import FastEmbedder, StoryService, StoryWorkspaceService
from services.retrieval_service import EMBEDDING_BATCH_SIZE
from services.workflow_service import PendingCharacterFact


@pytest.mark.parametrize("method", ["save_draft", "append_to_draft"])
def test_restarting_discarded_draft_keeps_revision_guard_and_clears_proposals(tmp_path, method):
    story = StoryService(Database(tmp_path / "story.db"))
    story.create_character("Mara")
    workspace = StoryWorkspaceService(story)
    draft = workspace.append_to_draft(1, "Original", "First attempt.")
    workspace.save_pending_changes([PendingCharacterFact(type="character_fact", character="Mara",
                                                       fact="Old proposed fact.", evidence="First")])
    before = workspace.get_canon_revision()
    workspace.discard_current_draft()
    restarted = getattr(workspace, method)(1, "Restarted", "New attempt.")
    assert restarted.revision > draft.revision
    assert workspace.list_pending_changes() == []
    with pytest.raises(ValueError, match="draft revision conflict"):
        workspace.replace_current_draft("Stale overwrite.", draft.revision)
    assert workspace.get_canon_revision() == before
    assert story.get_chapter_by_number(1) is None


def test_document_embeddings_use_bounded_batches_without_loading_model():
    class Vector:
        def tolist(self):
            return [1.0, 0.0]

    class LocalModel:
        def embed(self, texts, *, batch_size):
            assert batch_size == EMBEDDING_BATCH_SIZE == 32
            return [Vector() for _ in texts]

    provider = FastEmbedder()
    provider._model = LocalModel()
    assert provider.embed_documents(["authority"] * 100) == [[1.0, 0.0]] * 100
