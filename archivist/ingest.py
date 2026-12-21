"""Ingest job: PDF outline and printed page labels to a versioned embedded index.

Run as `python -m archivist.ingest --edition "<edition and printing>"`. Exits non-zero
on any failure. Logs counts and coverage only, never corpus text, prompts or keys.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import logging
import math
import os
import re
import sys
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from io import BytesIO

from archivist import index as ix
from archivist.models import Busy, ConfigError, ModelClient, Rejected

log = logging.getLogger("archivist.ingest")

EMBED_BATCH = 100
CHUNK_WORDS = 350  # roughly 500 tokens
CHUNK_OVERLAP = 40
BUSY_BACKOFF_START_S = 5
BUSY_BACKOFF_CAP_S = 300
BUSY_MAX_ELAPSED_S = 3000  # wall clock since start, below the 3600 s job timeout
UNLABELLED_MAX = 0.10  # share of outline-covered pages that may lack a printed label
VERSION_RE = re.compile(r"^[0-9a-f]{64}-\d{8}T\d{6}Z$")


class IngestError(Exception):
    """A clear, owner-readable failure (no corpus text in the message)."""


@dataclass(frozen=True)
class Section:
    chapter: str
    section: str
    first: int  # physical page indexes, inclusive
    last: int


@dataclass(frozen=True)
class Extracted:
    sections: list[Section]
    texts: list[str]  # per physical page
    labels: list[str]  # printed label per physical page; "" = unlabelled
    merged: int = 0  # outline entries that share a start page with another


def extract(pdf: bytes) -> Extracted:
    from pypdf import PdfReader

    try:
        reader = PdfReader(BytesIO(pdf))
        if reader.is_encrypted:
            raise IngestError("PDF is encrypted")
        n = len(reader.pages)
        if "/PageLabels" not in reader.root_object:
            raise IngestError("PDF has no printed page labels")
        labels = list(reader.page_labels)
        # pypdf invents "1", "2", ... for pages before the first label range.
        nums = reader.root_object["/PageLabels"].get("/Nums") or []
        first_range = min((int(k) for k in nums[::2]), default=0)
        labels[:first_range] = [""] * min(first_range, n)
        outline = reader.outline
        if not outline:
            raise IngestError("PDF has no outline (chapters and sections)")
        entries: list[tuple[str, str, int]] = []

        def add(chapter: str, title: str, dest) -> None:
            page = reader.get_destination_page_number(dest)
            if page is not None and 0 <= page < n:
                entries.append((chapter, title, page))

        def nested(items: list, chapter: str) -> None:
            for it in items:
                if isinstance(it, list):
                    nested(it, chapter)
                else:
                    add(chapter, it.title, it)

        for i, it in enumerate(outline):
            if isinstance(it, list):
                continue
            add(it.title, it.title, it)
            if i + 1 < len(outline) and isinstance(outline[i + 1], list):
                nested(outline[i + 1], it.title)
        texts = [p.extract_text() or "" for p in reader.pages]
    except IngestError:
        raise
    except Exception as e:
        raise IngestError(f"PDF could not be read ({type(e).__name__})") from None
    if not entries:
        raise IngestError("PDF outline has no usable page destinations")
    entries.sort(key=lambda e: e[2])  # stable: outline order within a page
    # Entries sharing a start page become one section whose title joins them; a
    # chapter title that equals the chapter of a later entry is not repeated.
    groups: list[list[tuple[str, str, int]]] = []
    for e in entries:
        if groups and groups[-1][0][2] == e[2]:
            groups[-1].append(e)
        else:
            groups.append([e])
    sections = []
    for i, g in enumerate(groups):
        first = g[0][2]
        nxt = groups[i + 1][0][2] if i + 1 < len(groups) else n
        chapters = list(dict.fromkeys(c for c, _, _ in g))
        titles = list(dict.fromkeys(t for _, t, _ in g))
        if len(titles) > 1:
            titles = [t for t in titles if t not in chapters] or titles
        sections.append(
            Section(" / ".join(chapters), " / ".join(titles), first, nxt - 1)
        )
    covered = [p for s in sections for p in range(s.first, s.last + 1)]
    missing = [p for p in covered if not labels[p].strip()]
    if len(missing) == len(covered) or len(missing) > UNLABELLED_MAX * len(covered):
        raise IngestError(
            f"{len(missing)} of {len(covered)} outline pages have no printed page"
            " label (first physical pages: "
            + ", ".join(str(p + 1) for p in missing[:5])
            + ")"
        )
    return Extracted(sections, texts, labels, len(entries) - len(groups))


def chunk(
    ex: Extracted, words: int = CHUNK_WORDS, overlap: int = CHUNK_OVERLAP
) -> list[dict]:
    out = []
    for s in ex.sections:
        toks = [  # unlabelled pages are never cited, so they are not chunked
            (w, p)
            for p in range(s.first, s.last + 1)
            if ex.labels[p].strip()
            for w in ex.texts[p].split()
        ]
        step = words - overlap
        for i in range(0, len(toks), step):
            part = toks[i : i + words]
            out.append(
                {
                    "id": f"c{len(out) + 1:05d}",
                    "chapter": s.chapter,
                    "section": s.section,
                    "page_start": ex.labels[part[0][1]],
                    "page_end": ex.labels[part[-1][1]],
                    "text": " ".join(w for w, _ in part),
                }
            )
            if i + words >= len(toks):
                break
    return out


def _coverage(ex: Extracted) -> tuple[float, float, float]:
    n = len(ex.texts)
    covered = sum(s.last - s.first + 1 for s in ex.sections)
    return (
        covered / n,
        sum(1 for x in ex.labels if x.strip()) / n,
        sum(1 for t in ex.texts if t.strip()) / n,
    )


def embed_with_resume(
    store: ix.Store,
    client: ModelClient,
    key: str,
    texts: list[str],
    sleep: Callable[[float], None] = time.sleep,
    now: Callable[[], datetime] = lambda: datetime.now(UTC),
) -> list[list[float]]:
    """Embed per batch, persisting each batch so a rerun resumes; bounded Busy wait."""
    vectors: list[list[float]] = []
    started = now()
    saved_any = False
    backoff = BUSY_BACKOFF_START_S
    for b, i in enumerate(range(0, len(texts), EMBED_BATCH)):
        name = f"work/{key}/{b:05d}.json"
        saved = store.get(name)
        if saved is not None:
            vectors.extend(json.loads(saved))
            saved_any = True
            continue
        while True:
            try:
                got = client.embed(texts[i : i + EMBED_BATCH])
                break
            except Rejected as r:  # status and model id only: no text, key or body
                log.error(
                    "ingest_embed_rejected status=%s model=%s batch=%d",
                    r.status,
                    client.embedding_model,
                    b,
                )
                raise
            except Busy as busy:
                wait = max(busy.retry_after, backoff)
                waited = int((now() - started).total_seconds())
                if waited + wait > BUSY_MAX_ELAPSED_S:
                    raise IngestError(
                        f"embedding model stayed busy for {waited}s"
                        + (
                            "; progress is saved, rerun the job later to resume"
                            if saved_any
                            else "; nothing was embedded yet"
                        )
                    ) from None
                log.warning("embedding busy, waiting %ss", wait)
                sleep(wait)
                backoff = min(BUSY_BACKOFF_CAP_S, backoff * 2)
        store.put(name, json.dumps(got).encode())
        vectors.extend(got)
        saved_any = True
    return vectors


def prune(store: ix.Store, keep: int = ix.RETAIN_VERSIONS, pins=None) -> list[str]:
    """Delete all but the newest `keep` versions; the current one is always kept.

    Only folders named <sha256>-<utc> count; anything else under index/ is ignored.
    With a pin registry, versions referenced by evaluation runs are kept and the rest
    are claimed before deletion. If the registry cannot be reached nothing is deleted.
    """
    names = store.list("index/")
    folder = {n: n.split("/")[1] for n in names if n.count("/") >= 2}
    versions = {v for v in folder.values() if VERSION_RE.match(v)}
    newest = sorted(versions, key=lambda v: v.rsplit("-", 1)[1], reverse=True)
    drop = set(newest[keep:]) - {ix.current_version(store)}
    if pins is not None:
        try:
            drop = set(pins.claim(sorted(drop)))
        except Exception as e:  # fail closed: retaining an index is always safe
            log.error(
                "pin_registry_unavailable type=%s; no index pruned", type(e).__name__
            )
            return []
    for n, v in folder.items():
        if v in drop:
            store.delete(n)
    if pins is not None:
        pins.finish(sorted(drop))
    return sorted(drop)


def run(
    store: ix.Store,
    client: ModelClient,
    edition: str,
    expected_model: str,
    pdf_name: str | None = None,
    now: Callable[[], datetime] = lambda: datetime.now(UTC),
    sleep: Callable[[float], None] = time.sleep,
    pins=None,
) -> str:
    """Ingest; returns the new (or already current) version name."""
    sources = [n for n in store.list("source/") if n.lower().endswith(".pdf")]
    if pdf_name:
        sources = [n for n in sources if n == f"source/{pdf_name}"]
    if len(sources) != 1:
        raise IngestError(
            f"expected exactly one PDF under source/, found {len(sources)}"
            + ("" if pdf_name else " (use --pdf to choose)")
        )
    pdf = store.get(sources[0]) or b""
    sha = hashlib.sha256(pdf).hexdigest()
    model = client.embedding_model
    if model != expected_model:  # AC-4: refuse before spending quota or writing
        raise IngestError("embedding model differs from EMBEDDING_MODEL_ID; refusing")

    cur = ix.current_version(store)
    cur_manifest = ix.read_manifest(store, cur) if cur else None
    if cur_manifest and (
        cur_manifest.pdf_sha256,
        cur_manifest.edition,
        cur_manifest.embedding_model,
        cur_manifest.schema_version,
    ) == (sha, edition, model, ix.SCHEMA_VERSION):
        log.info("index %s is already current; nothing to do", cur)
        return cur or ""

    ex = extract(pdf)
    chunks = chunk(ex)
    if not chunks:
        raise IngestError("PDF outline sections contain no text")
    outline_cov, label_cov, text_cov = _coverage(ex)
    texts = [c["text"] for c in chunks]
    key = hashlib.sha256("\0".join([sha, model, *texts]).encode()).hexdigest()[:24]
    vectors = embed_with_resume(store, client, key, texts, sleep, now)
    dims = {len(v) for v in vectors}
    if len(vectors) != len(chunks) or len(dims) != 1 or 0 in dims:
        raise IngestError("embedding results are inconsistent (count or length)")
    if not all(math.isfinite(x) for v in vectors for x in v):
        raise IngestError("embedding results contain non-finite values")
    manifest = ix.Manifest(
        schema_version=ix.SCHEMA_VERSION,
        edition=edition,
        pdf_sha256=sha,
        embedding_model=model,
        embedding_dims=dims.pop(),
        chunk_count=len(chunks),
        pages=len(ex.texts),
        outline_coverage=round(outline_cov, 4),
        page_label_coverage=round(label_cov, 4),
        created_utc=now().strftime("%Y%m%dT%H%M%SZ"),
    )
    version = ix.version_name(manifest)
    lines = (
        ix.Chunk(**c, embedding=[round(x, 5) for x in v]).model_dump_json()
        for c, v in zip(chunks, vectors, strict=True)
    )
    store.put(f"index/{version}/chunks.jsonl", "\n".join(lines).encode())
    store.put(f"index/{version}/manifest.json", manifest.model_dump_json().encode())
    store.put(ix.CURRENT, version.encode())  # atomic flip, only after a full write
    dropped = prune(store, pins=pins)
    for n in store.list("work/"):  # this run's and any stale progress; never index/
        store.delete(n)
    log.info(
        "ingest done: version=%s chunks=%d outline_coverage=%.1f%% "
        "page_label_coverage=%.1f%% text_page_coverage=%.1f%% "
        "merged_outline_entries=%d embedding_model=%s embedding_dims=%d pruned=%d",
        version,
        manifest.chunk_count,
        outline_cov * 100,
        label_cov * 100,
        text_cov * 100,
        ex.merged,
        model,
        manifest.embedding_dims,
        len(dropped),
    )
    return version


def main(argv: list[str] | None = None) -> int:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    ap = argparse.ArgumentParser(prog="archivist.ingest")
    ap.add_argument("--edition", required=True, help="edition and printing")
    ap.add_argument("--pdf", help="object name under source/ (default: the only PDF)")
    args = ap.parse_args(argv)
    try:
        from archivist.models import from_env

        bucket = os.environ.get("CORPUS_BUCKET")
        if not bucket:
            raise ConfigError("missing env: CORPUS_BUCKET")
        client = from_env()
        from archivist.docstore import FirestoreDocStore
        from archivist.index_pins import PinRegistry

        pins = PinRegistry(FirestoreDocStore(os.environ.get("GOOGLE_CLOUD_PROJECT")))
        run(
            ix.GcsStore(bucket),
            client,
            args.edition,
            os.environ["EMBEDDING_MODEL_ID"],
            args.pdf,
            pins=pins,
        )
    except (IngestError, ConfigError) as e:
        log.error("ingest failed: %s", e)
        return 1
    except Exception as e:  # message may carry provider detail; log the type only
        log.error("ingest failed unexpectedly (%s)", type(e).__name__)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
