"""Index format shared by the ingest job (writer) and the index loader (reader).

Layout in the corpus bucket (schema_version 1):

  index/<pdf-sha256>-<utc>/chunks.jsonl   one Chunk JSON object per line
  index/<pdf-sha256>-<utc>/manifest.json  Manifest JSON, written after chunks.jsonl
  index/current                           text object: the version folder name

<utc> is %Y%m%dT%H%M%SZ. A version is complete only when its manifest exists;
`index/current` is written last, so a reader never sees a partial version.
Embedding contract (also for #15 queries): the manifest's embedding_model and
embedding_dims (768 by default, archibot.models.EMBEDDING_DIMS) must equal the runtime
EMBEDDING_MODEL_ID and dims; vectors are L2-normalised (cosine = dot product);
documents use task "document" (RETRIEVAL_DOCUMENT), questions task "query"
(RETRIEVAL_QUERY). The loader rejects chunks whose vector length differs from
embedding_dims; the caller compares the model and dims with its configuration.
Runtime notes: EMBEDDING_DIMS is a code constant (768); EMBEDDING_MODEL_ID must be set
(unset fails closed: /health 503 embedding_mismatch). The app loads the index once at
startup and never reloads it.
Page labels (page_start, page_end) are the PDF's printed labels ("iv", "12"), never
physical page numbers. Embeddings are rounded to 5 decimals.
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from typing import Protocol

import numpy as np
from pydantic import BaseModel, ValidationError

log = logging.getLogger("archibot.index")

SCHEMA_VERSION = 1
CURRENT = "index/current"
RETAIN_VERSIONS = 3


class Store(Protocol):
    """Object-store seam: names are bucket-relative."""

    def get(self, name: str) -> bytes | None: ...
    def put(self, name: str, data: bytes) -> None: ...
    def list(self, prefix: str) -> list[str]: ...
    def delete(self, name: str) -> None: ...


class Passage(BaseModel):
    """A chunk without its vector: what retrieval returns (citation fields + text)."""

    id: str
    chapter: str
    section: str
    page_start: str
    page_end: str
    text: str


class Chunk(Passage):
    embedding: list[float]


class Manifest(BaseModel):
    schema_version: int
    edition: str
    pdf_sha256: str
    embedding_model: str
    embedding_dims: int
    chunk_count: int
    pages: int
    outline_coverage: float  # share of PDF pages that belong to an outline section
    page_label_coverage: float  # share of PDF pages that carry a printed label
    created_utc: str


@dataclass(frozen=True)
class Index:
    version: str
    manifest: Manifest
    chunks: list[Chunk]

    @property
    def embedding_model(self) -> str:
        return self.manifest.embedding_model

    @property
    def embedding_dims(self) -> int:
        return self.manifest.embedding_dims


class IndexLoadError(Exception):
    """The stored index is missing or does not match the schema."""


class IndexMismatch(IndexLoadError):
    """The index embedding model or dimension differs from the runtime's."""


def version_name(manifest: Manifest) -> str:
    return f"{manifest.pdf_sha256}-{manifest.created_utc}"


def current_version(store: Store) -> str | None:
    raw = store.get(CURRENT)
    return raw.decode().strip() if raw else None


def read_manifest(store: Store, version: str) -> Manifest | None:
    raw = store.get(f"index/{version}/manifest.json")
    return Manifest.model_validate_json(raw) if raw else None


def load_index(
    store: Store,
    version: str | None = None,
    *,
    embedding_model: str | None = None,
    embedding_dims: int | None = None,
) -> Index:
    """Load a complete index (the current one by default); raises IndexLoadError.

    When the runtime's embedding_model / embedding_dims are given they must equal the
    manifest's, else IndexMismatch (queries would be embedded in another space).
    """
    version = version or current_version(store)
    if not version:
        raise IndexLoadError("no current index")
    try:
        manifest = read_manifest(store, version)
        raw = store.get(f"index/{version}/chunks.jsonl")
        if manifest is None or raw is None:
            raise IndexLoadError(f"index {version} is incomplete")
        if manifest.schema_version != SCHEMA_VERSION:
            raise IndexLoadError(f"unsupported index schema {manifest.schema_version}")
        if (embedding_model, embedding_dims) != (None, None) and (
            manifest.embedding_model != embedding_model
            or manifest.embedding_dims != embedding_dims
        ):
            raise IndexMismatch(
                f"index {version} was built with {manifest.embedding_model}/"
                f"{manifest.embedding_dims}, runtime uses {embedding_model}/"
                f"{embedding_dims}"
            )
        chunks = [Chunk.model_validate(json.loads(ln)) for ln in raw.splitlines() if ln]
    except (
        ValidationError,
        ValueError,
    ) as e:  # never echo the input: it is corpus text
        raise IndexLoadError(
            f"index {version} is corrupt ({type(e).__name__})"
        ) from None
    if any(len(c.embedding) != manifest.embedding_dims for c in chunks):
        raise IndexLoadError(f"index {version} has vectors of the wrong length")
    if len({c.id for c in chunks}) != len(chunks):
        raise IndexLoadError(f"index {version} has duplicate chunk ids")
    if len(chunks) != manifest.chunk_count:
        raise IndexLoadError(f"index {version} chunk count does not match its manifest")
    return Index(version, manifest, chunks)


@dataclass(frozen=True)
class Hit:
    passage: Passage
    score: float  # cosine similarity, -1..1


class Retriever:
    """In-memory cosine search over one loaded index (read-only, thread-safe).

    Interface for the ask service: `top_k(query_vector, k) -> list[Hit]`, best first.
    Vectors are held as one float32 matrix (3000 x 768 is ~9 MB); passages keep the
    citation fields (id, chapter, section, page_start, page_end) and text.
    """

    def __init__(self, index: Index):
        m = np.asarray([c.embedding for c in index.chunks], dtype=np.float32)
        m = m.reshape(len(index.chunks), index.embedding_dims)
        norms = np.linalg.norm(m, axis=1, keepdims=True)
        # a finite row can still overflow float32 when squared (norm = inf)
        if not np.isfinite(m).all() or not np.isfinite(norms).all():
            raise IndexLoadError(f"index {index.version} has non-finite vectors")
        # shortcut: stored vectors are ~unit (5-decimal rounding); renormalise so scores
        # are exact cosines. Zero rows stay zero and score 0.
        self.matrix = np.divide(m, norms, out=np.zeros_like(m), where=norms > 0)
        self.passages = [
            Passage(**c.model_dump(exclude={"embedding"})) for c in index.chunks
        ]
        self._by_id = {p.id: p for p in self.passages}
        self.version, self.manifest = index.version, index.manifest
        self.dims = index.embedding_dims

    def __len__(self) -> int:
        return len(self.passages)

    def get(self, chunk_id: str) -> Passage | None:
        """The passage with this id (citation ids resolve here), or None."""
        return self._by_id.get(chunk_id)

    def get_many(self, ids: list[str]) -> list[Passage]:
        """Passages for the known ids, in the given order; unknown ids are skipped."""
        return [p for i in ids if (p := self._by_id.get(i))]

    def top_k(self, query: list[float], k: int) -> list[Hit]:
        """The k most similar passages, best first; ties keep index order.

        ValueError for a bad query (wrong length, non-finite, zero) or k < 0; k = 0
        gives []; k above the chunk count returns every chunk.
        """
        q = np.asarray(query, dtype=np.float32)
        if q.shape != (self.dims,):
            raise ValueError(f"query has {q.size} dims, index has {self.dims}")
        if k < 0:
            raise ValueError("k must be >= 0")
        # the norm check also catches finite values that overflow float32 when squared
        if not np.isfinite(q).all() or not 0 < (n := float(np.linalg.norm(q))) < np.inf:
            raise ValueError("query vector must be finite and non-zero")
        scores = self.matrix @ (q / n)
        order = np.argsort(-scores, kind="stable")[:k]
        return [Hit(self.passages[i], float(scores[i])) for i in order]


@dataclass(frozen=True)
class IndexState:
    """status: not_loaded | loaded | failed | mismatch; reason is a short code."""

    status: str = "not_loaded"
    reason: str = "loading"
    retriever: Retriever | None = None


def load_state(make_store, embedding_model: str, embedding_dims: int) -> IndexState:
    """Load the current index; never raises. Logs codes and ids only, no corpus text."""
    try:
        index = load_index(
            make_store(),
            embedding_model=embedding_model,
            embedding_dims=embedding_dims,
        )
        state = IndexState("loaded", "ok", Retriever(index))
        log.info(
            "index_loaded version=%s chunks=%d",
            index.version,
            state.retriever.__len__(),
        )
        return state
    except IndexMismatch as e:
        log.error("index_mismatch %s", e)
        return IndexState("mismatch", "embedding_mismatch")
    except IndexLoadError as e:
        log.error("index_load_failed %s", e)
        reason = "no_index" if str(e) == "no current index" else "invalid_index"
        return IndexState("failed", reason)
    except (
        Exception
    ) as e:  # store/network/config: type only, the message may be anything
        log.error("index_load_error %s", type(e).__name__)
        return IndexState("failed", "load_error")


class GcsStore:
    def __init__(self, bucket: str, client=None):
        from google.cloud import storage

        self.bucket = (client or storage.Client()).bucket(bucket)

    def get(self, name: str) -> bytes | None:
        blob = self.bucket.blob(name)
        return blob.download_as_bytes() if blob.exists() else None

    def put(self, name: str, data: bytes) -> None:
        self.bucket.blob(name).upload_from_string(data)

    def list(self, prefix: str) -> list[str]:
        return [b.name for b in self.bucket.list_blobs(prefix=prefix)]

    def delete(self, name: str) -> None:
        self.bucket.blob(name).delete()
