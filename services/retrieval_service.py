from __future__ import annotations

import heapq
import math
import json
import re
import sqlite3
import tempfile
from array import array
from dataclasses import dataclass
from datetime import datetime, timezone
from hashlib import sha256
from pathlib import Path
from typing import Iterable, Protocol, Sequence

from .story_service import StoryService
from database import CURRENT_SCHEMA_VERSION, V3_SCHEMA, INDEX_MANIFEST_SCHEMA


DEFAULT_EMBEDDING_MODEL = "BAAI/bge-small-en-v1.5"
DEFAULT_MODEL_CACHE = Path(__file__).resolve().parents[1] / "data" / "models"
EMBEDDING_BATCH_SIZE = 32
INDEX_VERSION = 1
CHUNKING_VERSION = 1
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
        self.dimension = 384 if model_name == DEFAULT_EMBEDDING_MODEL else None

    def embed_documents(self, texts: Sequence[str]) -> list[list[float]]:
        if not texts:
            return []
        model = self._load()
        return [vector.tolist() for vector in model.embed(list(texts), batch_size=EMBEDDING_BATCH_SIZE)]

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
        """Stage bounded embedding batches off-database, then promote atomically."""
        starting_revision = self._canonical_revision()
        starting_canon_revision = self._canon_revision()
        chunks = self._collect_chunks()
        schema_version = self.database.schema_status()["schema_version"]
        insert = """INSERT INTO semantic_chunks (
            source_type, source_id, chunk_kind, chunk_index, chapter_number, title,
            character_name, text, content_hash, model_name, dimension, embedding
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)"""
        with tempfile.TemporaryDirectory(prefix="story-index-build-") as staging_dir:
            stage = sqlite3.connect(Path(staging_dir) / "index.db")
            stage.row_factory = sqlite3.Row
            try:
                sql = self._cache_table_sql("semantic_chunks")
                stage.execute(sql)
                dimension = None
                for offset in range(0, len(chunks), EMBEDDING_BATCH_SIZE):
                    batch = chunks[offset:offset + EMBEDDING_BATCH_SIZE]
                    vectors = self.embedder.embed_documents([chunk.embedding_text for chunk in batch])
                    if len(vectors) != len(batch):
                        raise RetrievalConfigurationError("embedding provider returned a different number of vectors")
                    batch_dimension = self._validate_vectors(vectors)
                    if dimension is not None and dimension != batch_dimension:
                        raise RetrievalConfigurationError("embedding dimensions changed during rebuild")
                    dimension = batch_dimension
                    stage.executemany(insert, [
                        (*self._chunk_values(chunk), self.embedder.model_name, dimension, self._pack_vector(vector))
                        for chunk, vector in zip(batch, vectors, strict=True)
                    ])
                if dimension is None:
                    dimension = self._validate_vectors([self.embedder.embed_query("embedding dimension probe")])
                configured_dimension = getattr(self.embedder, "dimension", None)
                if configured_dimension is not None and configured_dimension != dimension:
                    raise RetrievalConfigurationError("embedding dimension differs from configured model")
                stage.commit()
                source_digest = self._chunk_digest(chunks)
                staged_digest, vector_digest, count = self._stored_digests(stage)
                if staged_digest != source_digest or count != len(chunks):
                    raise RetrievalConfigurationError("staged index validation failed")
                rebuilt_at = datetime.now(timezone.utc).isoformat()
                with self.database.connect() as connection:
                    connection.execute("BEGIN IMMEDIATE")
                    current_revision = connection.execute("SELECT revision FROM search_canonical_revision WHERE id=1").fetchone()[0]
                    if (current_revision != starting_revision
                            or connection.execute("SELECT revision FROM canon_state WHERE id=1").fetchone()[0] != starting_canon_revision
                            or connection.execute("PRAGMA user_version").fetchone()[0] != schema_version):
                        raise RuntimeError("canonical story changed during indexing; rebuild again")
                    if self._chunk_digest(self._collect_chunks()) != source_digest:
                        raise RuntimeError("canonical sources changed during indexing; rebuild again")
                    # Recreate only cache tables; never require them to read canon.
                    for table in ("semantic_chunks", "semantic_index_state", "semantic_index_manifest"):
                        connection.execute(f"DROP TABLE IF EXISTS {table}")
                        connection.execute(self._cache_table_sql(table))
                    connection.execute("DELETE FROM semantic_chunks")
                    connection.executemany(insert, (
                        tuple(row[field] for field in self._chunk_fields()) +
                        (row["model_name"], row["dimension"], row["embedding"])
                        for row in stage.execute("SELECT * FROM semantic_chunks ORDER BY id")
                    ))
                    connection.execute("DELETE FROM semantic_index_state")
                    connection.execute("""INSERT INTO semantic_index_state
                        VALUES (1, ?, ?, ?, ?, ?)""",
                        (self.embedder.model_name, dimension, starting_revision, len(chunks), rebuilt_at))
                    connection.execute("DELETE FROM semantic_index_manifest")
                    connection.execute("""INSERT INTO semantic_index_manifest VALUES
                        (1, ?, ?, ?, ?, ?, ?, ?, ?, 1, ?, ?)""",
                        (self._project_id(), INDEX_VERSION, schema_version, CHUNKING_VERSION,
                         len({(c.source_type, c.source_id) for c in chunks}), starting_canon_revision, source_digest,
                         vector_digest, rebuilt_at, rebuilt_at))
                    connection.execute("CREATE INDEX idx_semantic_chunks_source ON semantic_chunks(source_type, source_id)")
            finally:
                stage.close()
        return {
            "ok": True,
            "action": "rebuilt",
            "model_name": self.embedder.model_name,
            "dimension": dimension,
            "chunk_count": len(chunks),
            "canonical_revision": starting_revision,
            "rebuilt_at": rebuilt_at,
            "project_id": self._project_id() or None,
            "schema_version": schema_version,
            "index_version": INDEX_VERSION,
            "chunking_version": CHUNKING_VERSION,
            "build_complete": True,
            "indexed_canon_revision": starting_canon_revision,
        }

    @staticmethod
    def _cache_table_sql(table):
        # Fixed application-owned definitions; no SQL or paths from callers.
        schema = INDEX_MANIFEST_SCHEMA if table == "semantic_index_manifest" else V3_SCHEMA
        return re.search(r"CREATE TABLE IF NOT EXISTS " + table + r" \(.*?\n\);", schema, re.S).group(0)

    def _project_id(self) -> str:
        # Registered filenames are generated IDs, never user-controlled labels.
        name = self.database.path.stem
        return name if re.fullmatch(r"story_[0-9a-f]{24}", name) else ""

    @staticmethod
    def _chunk_fields():
        return ("source_type", "source_id", "chunk_kind", "chunk_index", "chapter_number",
                "title", "character_name", "text", "content_hash")

    @classmethod
    def _chunk_values(cls, chunk):
        return tuple(getattr(chunk, field) for field in cls._chunk_fields())

    @staticmethod
    def _digest_values(values):
        digest = sha256()
        for value in values:
            digest.update(json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode())
            digest.update(b"\n")
        return digest.hexdigest()

    @classmethod
    def _chunk_digest(cls, chunks):
        return cls._digest_values(cls._chunk_values(c) for c in sorted(
            chunks, key=lambda c: (c.source_type, c.source_id, c.chunk_kind, c.chunk_index)))

    @classmethod
    def _stored_digests(cls, connection):
        rows = connection.execute("SELECT * FROM semantic_chunks ORDER BY source_type, source_id, chunk_kind, chunk_index")
        digest, vectors, count = sha256(), sha256(), 0
        for row in rows:
            digest.update(json.dumps(tuple(row[f] for f in cls._chunk_fields()), ensure_ascii=False, separators=(",", ":")).encode())
            digest.update(b"\n")
            blob = row["embedding"]
            values = cls._unpack_vector(blob, row["dimension"])
            cls._validate_vectors([values])
            vectors.update(json.dumps((row["model_name"], row["dimension"])).encode())
            vectors.update(blob)
            count += 1
        return digest.hexdigest(), vectors.hexdigest(), count

    def status(self, *, deep: bool = True) -> dict[str, object]:
        try:
            result = self._status(deep=deep)
        except (sqlite3.DatabaseError, IndexError, TypeError, ValueError, OverflowError):
            result = {"state": "invalid", "health": "invalid", "stale": True,
                    "rebuild_required": True, "canonical_revision": self._canonical_revision(),
                    "indexed_revision": None, "model_name": None, "dimension": None,
                    "chunk_count": 0, "rebuilt_at": None,
                    "integrity_error": "Semantic cache metadata or tables are unreadable; rebuild required."}
        result.setdefault("project_id", self._project_id() or None)
        result.setdefault("current_canon_revision", self._canon_revision())
        result.setdefault("indexed_canon_revision", None)
        result.setdefault("schema_version", None)
        result.setdefault("index_version", None)
        result.setdefault("chunking_version", None)
        result.setdefault("build_complete", False)
        result["validation_level"] = "full" if deep else "metadata"
        return result

    def _status(self, *, deep: bool = True) -> dict[str, object]:
        current_revision = self._canonical_revision()
        with self.database.connect() as connection:
            tables = {row[0] for row in connection.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            if not {"semantic_chunks", "semantic_index_state", "semantic_index_manifest"}.issubset(tables):
                return {"state": "unbuilt", "health": "missing", "stale": True,
                        "rebuild_required": True, "canonical_revision": current_revision,
                        "indexed_revision": None, "model_name": None, "dimension": None,
                        "chunk_count": 0, "rebuilt_at": None}
            row = connection.execute(
                "SELECT * FROM semantic_index_state WHERE id = 1"
            ).fetchone()
            manifest = connection.execute("SELECT * FROM semantic_index_manifest WHERE id=1").fetchone()
            if manifest is not None:
                for field in ("created_at", "updated_at"):
                    datetime.fromisoformat(manifest[field])
            if row is not None:
                datetime.fromisoformat(row["rebuilt_at"])
                if any(not isinstance(row[field], int) or row[field] < 0 for field in
                       ("dimension", "canonical_revision", "chunk_count")):
                    raise ValueError("invalid numeric cache metadata")
            integrity_error = None
            building = manifest is not None and manifest["build_complete"] == 0
            actual_count = connection.execute("SELECT COUNT(*) FROM semantic_chunks").fetchone()[0]
            if row is not None:
                if manifest is None:
                    integrity_error = "index manifest is missing; rebuild required"
                elif (manifest["project_id"] != self._project_id()
                      or manifest["index_version"] != INDEX_VERSION
                      or manifest["schema_version"] != CURRENT_SCHEMA_VERSION
                      or manifest["chunking_version"] != CHUNKING_VERSION
                      or manifest["build_complete"] not in (0, 1)):
                    integrity_error = "index project, schema or configuration does not match"
                elif row["model_name"] != self.embedder.model_name or (
                    getattr(self.embedder, "dimension", None) is not None
                    and row["dimension"] != self.embedder.dimension
                ):
                    integrity_error = "configured embedding model or dimension differs from the index"
                elif row["dimension"] <= 0 or row["canonical_revision"] > current_revision:
                    integrity_error = "invalid index metadata"
                elif not building and deep:
                    try:
                        source_digest, vector_digest, count = self._stored_digests(connection)
                        if (count != row["chunk_count"] or source_digest != manifest["source_digest"]
                                or vector_digest != manifest["vector_digest"]):
                            integrity_error = "index checksum or chunk count mismatch"
                    except (RetrievalConfigurationError, ValueError, TypeError, OverflowError):
                        integrity_error = "index vectors are corrupt"
            if row is not None and row["canonical_revision"] == current_revision:
                actual_count = connection.execute("SELECT COUNT(*) FROM semantic_chunks").fetchone()[0]
                if actual_count != row["chunk_count"]:
                    integrity_error = "semantic chunk count does not match index metadata"
                elif connection.execute(
                    """SELECT 1 FROM semantic_chunks AS chunk WHERE
                       model_name != ? OR dimension != ? OR length(embedding) != dimension * 4
                       OR (source_type='chapter' AND NOT EXISTS
                           (SELECT 1 FROM chapters WHERE id=chunk.source_id AND number IS chunk.chapter_number))
                       OR (source_type='lore' AND NOT EXISTS
                           (SELECT 1 FROM lore_entries WHERE id=chunk.source_id))
                       OR (source_type='event' AND NOT EXISTS
                           (SELECT 1 FROM story_events WHERE id=chunk.source_id))
                       OR (source_type='character_fact' AND NOT EXISTS
                           (SELECT 1 FROM character_facts WHERE id=chunk.source_id))
                       LIMIT 1""",
                    (row["model_name"], row["dimension"]),
                ).fetchone():
                    integrity_error = "semantic index contains invalid vectors or canonical source references"
        if row is None:
            return {
                "state": "invalid" if actual_count else ("building" if building else "unbuilt"),
                "health": "invalid" if actual_count else ("building" if building else "missing"),
                "rebuild_required": True,
                "stale": True,
                "canonical_revision": current_revision,
                "indexed_revision": None,
                "model_name": None,
                "dimension": None,
                "chunk_count": 0,
                "rebuilt_at": None,
            }
        if deep and not integrity_error and not building and row["canonical_revision"] == current_revision:
            canonical_chunks = self._collect_chunks()
            if (self._chunk_digest(canonical_chunks) != manifest["source_digest"]
                    or len({(c.source_type, c.source_id) for c in canonical_chunks}) != manifest["source_count"]):
                integrity_error = "index sources do not match canonical story content"
            # Collection uses domain reads; reject a concurrent write, too.
            if self._canonical_revision() != current_revision:
                current_revision = self._canonical_revision()
        stale = (row["canonical_revision"] != current_revision or integrity_error is not None
                 or (manifest is not None and manifest["canon_revision"] != self._canon_revision()))
        state = "invalid" if integrity_error else ("building" if building else ("stale" if stale else "ready"))
        result = {
            "state": state,
            "health": "fresh" if state == "ready" else state,
            "stale": stale or building,
            "rebuild_required": state != "ready",
            "canonical_revision": current_revision,
            "indexed_revision": row["canonical_revision"],
            "model_name": row["model_name"],
            "dimension": row["dimension"],
            "chunk_count": row["chunk_count"],
            "rebuilt_at": row["rebuilt_at"],
            "project_id": self._project_id() or None,
            "current_canon_revision": self._canon_revision(),
            "indexed_canon_revision": manifest["canon_revision"] if manifest else None,
            "schema_version": manifest["schema_version"] if manifest else None,
            "index_version": manifest["index_version"] if manifest else None,
            "chunking_version": manifest["chunking_version"] if manifest else None,
            "source_count": manifest["source_count"] if manifest else None,
            "build_complete": bool(manifest["build_complete"]) if manifest else False,
            "created_at": manifest["created_at"] if manifest else None,
            "updated_at": manifest["updated_at"] if manifest else None,
        }
        if integrity_error:
            result["integrity_error"] = integrity_error
        return result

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
                "ok": False,
                **base_result,
                "results": [],
                "error": {
                    "code": "semantic_index_" + index_status["health"],
                    "message": "Semantic index is unavailable or incompatible; rebuild required.",
                    "rebuild_required": True,
                    "indexed_revision": index_status["indexed_revision"],
                    "current_revision": index_status["canonical_revision"],
                },
                "warning": (
                    "semantic index integrity check failed; rebuild required"
                    if index_status["state"] == "invalid"
                    else "semantic index must be rebuilt before searching"
                ),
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
            index_status.update(state="invalid", health="invalid", stale=True, rebuild_required=True)
            return {"ok": False, **base_result, "results": [],
                    "error": {"code": "semantic_index_invalid", "message": "Query embedding dimension differs from the stored index.", "rebuild_required": True}}
        self._validate_vectors([query_vector])
        rows = self._candidate_rows(selected_types)
        best: list[tuple[float, int, object]] = []
        for row in rows:
            if row["model_name"] != self.embedder.model_name or row["dimension"] != len(query_vector):
                return {"ok": False, **base_result, "results": [],
                        "error": {"code": "semantic_index_invalid", "message": "Index configuration changed during search; retry.", "rebuild_required": True}}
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
        if (self._canonical_revision() != index_status["canonical_revision"]
                or self._canon_revision() != index_status["current_canon_revision"]):
            return {"ok": False, **base_result, "results": [],
                    "error": {"code": "semantic_index_stale", "message": "Canon changed during search; retry after rebuilding.", "rebuild_required": True}}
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

    def _canon_revision(self) -> int:
        with self.database.connect() as connection:
            return int(connection.execute("SELECT revision FROM canon_state WHERE id=1").fetchone()[0])

    @staticmethod
    def _validate_vectors(vectors: Sequence[Sequence[float]]) -> int:
        dimension = len(vectors[0])
        if dimension <= 0 or any(len(vector) != dimension for vector in vectors):
            raise RetrievalConfigurationError(
                "embedding provider returned invalid vector dimensions"
            )
        if any(not math.isfinite(value) for vector in vectors for value in vector):
            raise RetrievalConfigurationError("embedding provider returned non-finite values")
        return dimension

    @staticmethod
    def _pack_vector(vector: Sequence[float]) -> bytes:
        try:
            packed = array("f", (float(value) for value in vector))
        except (OverflowError, ValueError) as exc:
            raise RetrievalConfigurationError("embedding values cannot be stored as float32") from exc
        if any(not math.isfinite(value) for value in packed):
            raise RetrievalConfigurationError("embedding values overflow float32")
        return packed.tobytes()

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
