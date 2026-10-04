from __future__ import annotations

import heapq
import math
from array import array
from dataclasses import dataclass
from datetime import datetime, timezone
from hashlib import sha256
from pathlib import Path
from typing import Iterable, Protocol, Sequence

from .story_service import StoryService


DEFAULT_EMBEDDING_MODEL = "BAAI/bge-small-en-v1.5"
DEFAULT_MODEL_CACHE = Path(__file__).resolve().parents[1] / "data" / "models"
ALLOWED_SOURCE_TYPES = frozenset(
    {"chapter", "lore", "event", "character_fact"}
)
MAX_QUERY_CHARACTERS = 1_000
MAX_RESULTS = 20
MAX_EXCERPT_CHARACTERS = 600
MAX_CHUNK_CHARACTERS = 800
CHUNK_OVERLAP_CHARACTERS = 120
MIN_RELEVANCE_SCORE = 0.55


class RetrievalConfigurationError(RuntimeError):
    """Raised when the configured local embedding runtime is unavailable."""


class EmbeddingProvider(Protocol):
    model_name: str

    def embed_documents(self, texts: Sequence[str]) -> list[list[float]]: ...

    def embed_query(self, text: str) -> list[float]: ...


class FastEmbedder:
    """Lazy local FastEmbed adapter; searches never download model files."""

    def __init__(
        self,
        model_name: str = DEFAULT_EMBEDDING_MODEL,
        *,
        allow_download: bool = False,
        cache_dir: str | Path | None = None,
    ) -> None:
        self.model_name = model_name
        self.allow_download = allow_download
        self.cache_dir = str(cache_dir or DEFAULT_MODEL_CACHE)
        self._model = None

    def embed_documents(self, texts: Sequence[str]) -> list[list[float]]:
        if not texts:
            return []
        model = self._load()
        return [vector.tolist() for vector in model.embed(list(texts))]

    def embed_query(self, text: str) -> list[float]:
        model = self._load()
        return next(model.query_embed(text)).tolist()

    def _load(self):
        if self._model is not None:
            return self._model
        try:
            from fastembed import TextEmbedding
        except ImportError as exc:
            raise RetrievalConfigurationError(
                "fastembed is not installed; install the project dependencies"
            ) from exc
        try:
            self._model = TextEmbedding(
                model_name=self.model_name,
                cache_dir=self.cache_dir,
                local_files_only=not self.allow_download,
            )
        except Exception as exc:
            action = (
                "run search-index-rebuild with --allow-model-download"
                if not self.allow_download
                else "check model download access and retry"
            )
            raise RetrievalConfigurationError(
                f"local embedding model '{self.model_name}' is unavailable; {action}"
            ) from exc
        return self._model


@dataclass(frozen=True, slots=True)
class _Chunk:
    source_type: str
    source_id: int
    chunk_kind: str
    chunk_index: int
    chapter_number: int | None
    title: str | None
    character_name: str | None
    text: str
    embedding_text: str
    content_hash: str


def chunk_text(
    text: str,
    maximum_characters: int = MAX_CHUNK_CHARACTERS,
    overlap_characters: int = CHUNK_OVERLAP_CHARACTERS,
) -> list[str]:
    """Split prose at paragraph/sentence/word boundaries with bounded overlap."""
    cleaned = text.strip()
    if not cleaned:
        return []
    if maximum_characters <= 0:
        raise ValueError("maximum_characters must be greater than zero")
    if not 0 <= overlap_characters < maximum_characters:
        raise ValueError(
            "overlap_characters must be non-negative and smaller than the chunk"
        )

    chunks: list[str] = []
    start = 0
    while start < len(cleaned):
        hard_end = min(start + maximum_characters, len(cleaned))
        end = hard_end
        if hard_end < len(cleaned):
            segment = cleaned[start:hard_end]
            minimum_break = maximum_characters // 2
            candidates = [
                segment.rfind("\n\n", minimum_break),
                segment.rfind("\n", minimum_break),
                segment.rfind(". ", minimum_break),
                segment.rfind(" ", minimum_break),
            ]
            boundary = max(candidates)
            if boundary > 0:
                end = start + boundary + (2 if segment[boundary : boundary + 2] == ". " else 0)
        chunk = cleaned[start:end].strip()
        if chunk and (not chunks or chunk != chunks[-1]):
            chunks.append(chunk)
        if end >= len(cleaned):
            break
        next_start = max(end - overlap_characters, start + 1)
        while next_start < end and cleaned[next_start].isspace():
            next_start += 1
        start = next_start
    return chunks


class RetrievalService:
    """Own the derived local semantic index and bounded read-only retrieval."""

    def __init__(
        self, story_service: StoryService, embedder: EmbeddingProvider
    ) -> None:
        self.story_service = story_service
        self.database = story_service.database
        self.embedder = embedder

    def rebuild(self) -> dict[str, object]:
        starting_revision = self._canonical_revision()
        chunks = self._collect_chunks()
        vectors = self.embedder.embed_documents(
            [chunk.embedding_text for chunk in chunks]
        )
        if len(vectors) != len(chunks):
            raise RetrievalConfigurationError(
                "embedding provider returned a different number of vectors"
            )
        if vectors:
            dimension = self._validate_vectors(vectors)
        else:
            dimension = len(self.embedder.embed_query("embedding dimension probe"))
            if dimension <= 0:
                raise RetrievalConfigurationError(
                    "embedding provider returned an empty vector"
                )

        rebuilt_at = datetime.now(timezone.utc).isoformat()
        with self.database.connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            current_revision = connection.execute(
                "SELECT revision FROM search_canonical_revision WHERE id = 1"
            ).fetchone()["revision"]
            if current_revision != starting_revision:
                raise RuntimeError(
                    "canonical story changed during indexing; rebuild again"
                )
            connection.execute("DELETE FROM semantic_chunks")
            connection.executemany(
                """INSERT INTO semantic_chunks (
                       source_type, source_id, chunk_kind, chunk_index,
                       chapter_number, title, character_name, text, content_hash,
                       model_name, dimension, embedding
                   ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                [
                    (
                        chunk.source_type,
                        chunk.source_id,
                        chunk.chunk_kind,
                        chunk.chunk_index,
                        chunk.chapter_number,
                        chunk.title,
                        chunk.character_name,
                        chunk.text,
                        chunk.content_hash,
                        self.embedder.model_name,
                        dimension,
                        self._pack_vector(vector),
                    )
                    for chunk, vector in zip(chunks, vectors, strict=True)
                ],
            )
            connection.execute(
                """INSERT INTO semantic_index_state (
                       id, model_name, dimension, canonical_revision,
                       chunk_count, rebuilt_at
                   ) VALUES (1, ?, ?, ?, ?, ?)
                   ON CONFLICT(id) DO UPDATE SET
                       model_name = excluded.model_name,
                       dimension = excluded.dimension,
                       canonical_revision = excluded.canonical_revision,
                       chunk_count = excluded.chunk_count,
                       rebuilt_at = excluded.rebuilt_at""",
                (
                    self.embedder.model_name,
                    dimension,
                    starting_revision,
                    len(chunks),
                    rebuilt_at,
                ),
            )
        return {
            "ok": True,
            "action": "rebuilt",
            "model_name": self.embedder.model_name,
            "dimension": dimension,
            "chunk_count": len(chunks),
            "canonical_revision": starting_revision,
            "rebuilt_at": rebuilt_at,
        }

    def status(self) -> dict[str, object]:
        current_revision = self._canonical_revision()
        with self.database.connect() as connection:
            row = connection.execute(
                "SELECT * FROM semantic_index_state WHERE id = 1"
            ).fetchone()
        if row is None:
            return {
                "state": "unbuilt",
                "stale": True,
                "canonical_revision": current_revision,
                "indexed_revision": None,
                "model_name": None,
                "dimension": None,
                "chunk_count": 0,
                "rebuilt_at": None,
            }
        stale = row["canonical_revision"] != current_revision
        return {
            "state": "stale" if stale else "ready",
            "stale": stale,
            "canonical_revision": current_revision,
            "indexed_revision": row["canonical_revision"],
            "model_name": row["model_name"],
            "dimension": row["dimension"],
            "chunk_count": row["chunk_count"],
            "rebuilt_at": row["rebuilt_at"],
        }

    def search(
        self,
        query: str,
        limit: int = 5,
        source_types: list[str] | None = None,
    ) -> dict[str, object]:
        cleaned_query = query.strip()
        if not cleaned_query:
            raise ValueError("query must not be empty")
        if len(cleaned_query) > MAX_QUERY_CHARACTERS:
            raise ValueError(
                f"query must not exceed {MAX_QUERY_CHARACTERS} characters"
            )
        if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= MAX_RESULTS:
            raise ValueError(f"limit must be between 1 and {MAX_RESULTS}")
        selected_types = self._validate_source_types(source_types)
        index_status = self.status()
        base_result = {
            "query": cleaned_query,
            "source_types": selected_types,
            "limit": limit,
            "minimum_score": MIN_RELEVANCE_SCORE,
            "index": index_status,
        }
        if index_status["state"] != "ready":
            return {
                "ok": True,
                **base_result,
                "results": [],
                "warning": "semantic index must be rebuilt before searching",
            }
        if index_status["model_name"] != self.embedder.model_name:
            return {
                "ok": True,
                **base_result,
                "results": [],
                "warning": "configured embedding model differs from the index; rebuild required",
            }

        query_vector = self.embedder.embed_query(cleaned_query)
        if len(query_vector) != index_status["dimension"]:
            raise RetrievalConfigurationError(
                "query embedding dimension differs from the stored index"
            )
        rows = self._candidate_rows(selected_types)
        best: list[tuple[float, int, object]] = []
        for row in rows:
            vector = self._unpack_vector(row["embedding"], row["dimension"])
            score = self._cosine_similarity(query_vector, vector)
            if score < MIN_RELEVANCE_SCORE:
                continue
            item = (score, row["id"], row)
            if len(best) < limit:
                heapq.heappush(best, item)
            elif item[:2] > best[0][:2]:
                heapq.heapreplace(best, item)

        results = [
            self._result_payload(score, row)
            for score, _, row in sorted(best, key=lambda item: (-item[0], item[1]))
        ]
        return {
            "ok": True,
            **base_result,
            "results": results,
            "warning": None,
        }

    def _collect_chunks(self) -> list[_Chunk]:
        chunks: list[_Chunk] = []
        for chapter in self.story_service.list_chapters():
            if chapter.summary.strip():
                chunks.extend(
                    self._source_chunks(
                        "chapter",
                        chapter.id,
                        "summary",
                        chapter.summary,
                        chapter_number=chapter.number,
                        title=chapter.title,
                        split=False,
                    )
                )
            chunks.extend(
                self._source_chunks(
                    "chapter",
                    chapter.id,
                    "content",
                    chapter.content,
                    chapter_number=chapter.number,
                    title=chapter.title,
                )
            )

        for lore in self.story_service.list_lore_entries():
            chunks.extend(
                self._source_chunks(
                    "lore", lore.id, "content", lore.content, title=lore.title
                )
            )

        for event in self.story_service.get_timeline_events():
            chapter = (
                self.story_service.get_chapter(event.chapter_id)
                if event.chapter_id is not None
                else None
            )
            character = (
                self.story_service.get_character(event.character_id)
                if event.character_id is not None
                else None
            )
            chunks.extend(
                self._source_chunks(
                    "event",
                    event.id,
                    "description",
                    event.description,
                    chapter_number=chapter.number if chapter else None,
                    character_name=character.name if character else None,
                    split=False,
                )
            )

        for character in self.story_service.list_characters():
            for fact in self.story_service.list_character_facts(character.id):
                chunks.extend(
                    self._source_chunks(
                        "character_fact",
                        fact.id,
                        "fact",
                        fact.fact,
                        character_name=character.name,
                        split=False,
                    )
                )
        return chunks

    def _source_chunks(
        self,
        source_type: str,
        source_id: int,
        chunk_kind: str,
        text: str,
        *,
        chapter_number: int | None = None,
        title: str | None = None,
        character_name: str | None = None,
        split: bool = True,
    ) -> list[_Chunk]:
        parts = chunk_text(text) if split else ([text.strip()] if text.strip() else [])
        result: list[_Chunk] = []
        seen_hashes: set[str] = set()
        for part in parts:
            context = self._embedding_context(
                source_type,
                chunk_kind,
                part,
                chapter_number,
                title,
                character_name,
            )
            content_hash = sha256(context.encode("utf-8")).hexdigest()
            if content_hash in seen_hashes:
                continue
            seen_hashes.add(content_hash)
            result.append(
                _Chunk(
                    source_type=source_type,
                    source_id=source_id,
                    chunk_kind=chunk_kind,
                    chunk_index=len(result),
                    chapter_number=chapter_number,
                    title=title,
                    character_name=character_name,
                    text=part,
                    embedding_text=context,
                    content_hash=content_hash,
                )
            )
        return result

    @staticmethod
    def _embedding_context(
        source_type: str,
        chunk_kind: str,
        text: str,
        chapter_number: int | None,
        title: str | None,
        character_name: str | None,
    ) -> str:
        labels = [f"source: {source_type}", f"kind: {chunk_kind}"]
        if chapter_number is not None:
            labels.append(f"chapter: {chapter_number}")
        if title:
            labels.append(f"title: {title}")
        if character_name:
            labels.append(f"character: {character_name}")
        return "\n".join([*labels, text])

    def _canonical_revision(self) -> int:
        with self.database.connect() as connection:
            row = connection.execute(
                "SELECT revision FROM search_canonical_revision WHERE id = 1"
            ).fetchone()
        return int(row["revision"])

    @staticmethod
    def _validate_vectors(vectors: Sequence[Sequence[float]]) -> int:
        dimension = len(vectors[0])
        if dimension <= 0 or any(len(vector) != dimension for vector in vectors):
            raise RetrievalConfigurationError(
                "embedding provider returned invalid vector dimensions"
            )
        return dimension

    @staticmethod
    def _pack_vector(vector: Sequence[float]) -> bytes:
        return array("f", (float(value) for value in vector)).tobytes()

    @staticmethod
    def _unpack_vector(blob: bytes, dimension: int) -> list[float]:
        values = array("f")
        values.frombytes(blob)
        if len(values) != dimension:
            raise RetrievalConfigurationError("stored embedding has invalid dimensions")
        return values.tolist()

    @staticmethod
    def _cosine_similarity(
        first: Sequence[float], second: Sequence[float]
    ) -> float:
        dot = sum(a * b for a, b in zip(first, second, strict=True))
        first_norm = math.sqrt(sum(value * value for value in first))
        second_norm = math.sqrt(sum(value * value for value in second))
        if first_norm == 0 or second_norm == 0:
            return 0.0
        return dot / (first_norm * second_norm)

    @staticmethod
    def _validate_source_types(source_types: list[str] | None) -> list[str]:
        if source_types is None:
            return sorted(ALLOWED_SOURCE_TYPES)
        if not source_types:
            raise ValueError("source_types must not be empty when provided")
        cleaned: list[str] = []
        seen: set[str] = set()
        for source_type in source_types:
            value = source_type.strip()
            if value not in ALLOWED_SOURCE_TYPES:
                allowed = ", ".join(sorted(ALLOWED_SOURCE_TYPES))
                raise ValueError(f"source_types values must be one of: {allowed}")
            if value not in seen:
                cleaned.append(value)
                seen.add(value)
        return cleaned

    def _candidate_rows(self, source_types: list[str]) -> Iterable[object]:
        placeholders = ", ".join("?" for _ in source_types)
        with self.database.connect() as connection:
            return connection.execute(
                f"""SELECT * FROM semantic_chunks
                    WHERE source_type IN ({placeholders})
                    ORDER BY id""",
                source_types,
            ).fetchall()

    @staticmethod
    def _result_payload(score: float, row) -> dict[str, object]:
        metadata = {
            "chunk_kind": row["chunk_kind"],
            "chunk_index": row["chunk_index"],
            "title": row["title"],
            "character_name": row["character_name"],
            "content_hash": row["content_hash"],
        }
        return {
            "source_type": row["source_type"],
            "source_id": row["source_id"],
            "chapter_number": row["chapter_number"],
            "score": round(score, 6),
            "excerpt": row["text"][:MAX_EXCERPT_CHARACTERS],
            "excerpt_truncated": len(row["text"]) > MAX_EXCERPT_CHARACTERS,
            "metadata": metadata,
        }
