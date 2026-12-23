import logging

import pytest

from archibot import index as ix
from archibot import ingest as ing
from archibot.models import ConfigError
from tests.fakes import EMBED, FakeClock, FakeStore, make_client
from tests.ingest.pdfs import build

OK = '{"text": "ok"}'  # FakeTransport sentinel: default vectors
EDITION = "Fictional Handbook, 1st printing"


def store_with(pdf):
    return FakeStore({"source/book.pdf": pdf})


def go(store, client=None, clock=None, **kw):
    clock = clock or FakeClock()
    client = client or make_client(clock=clock)[0]
    return ing.run(
        store, client, kw.pop("edition", EDITION), kw.pop("model", EMBED),
        now=clock, sleep=clock.advance, **kw,
    )  # fmt: skip


def test_ac1_chunks_have_chapter_section_and_printed_label():
    store = store_with(build())
    idx = ix.load_index(store, go(store))
    got = {(c.chapter, c.section, c.page_start, c.page_end) for c in idx.chunks}
    assert got == {
        ("Preface", "Preface", "i", "ii"),
        ("Chapter One", "1.1 Alpha", "1", "1"),
        ("Chapter One", "1.2 Beta", "2", "3"),
        ("Chapter Two", "Chapter Two", "4", "4"),
        ("Chapter Two", "2.1 Gamma", "5", "5"),
    }
    by_section = {c.section: c for c in idx.chunks}
    assert "pg2" in by_section["1.1 Alpha"].text
    assert by_section["Preface"].page_start == "i"


def test_ac1_roman_offset_and_chunk_ids():
    store = store_with(build())
    idx = ix.load_index(store, go(store))
    assert [c.id for c in idx.chunks] == [f"c{i:05d}" for i in range(1, 6)]
    assert idx.manifest.pages == 7
    assert idx.manifest.page_label_coverage == 1.0
    assert idx.manifest.outline_coverage == 1.0


def test_small_chunks_split_within_section_with_page_range():
    ex = ing.extract(build())
    parts = ing.chunk(ex, words=8, overlap=2)
    s12 = [p for p in parts if p["section"] == "1.2 Beta"]
    assert len(s12) > 2
    assert s12[0]["page_start"] == "2" and s12[-1]["page_end"] == "3"


@pytest.mark.parametrize(
    "pdf,msg",
    [
        (build(labels=False), "no printed page labels"),
        (build(outline=False), "no outline"),
        (b"%PDF-1.4 not really", "could not be read"),
        (b"", "could not be read"),
    ],
)
def test_ac2_bad_pdf_fails_with_message_and_writes_nothing(pdf, msg):
    store = store_with(pdf)
    with pytest.raises(ing.IngestError, match=msg):
        go(store)
    assert store.puts == []


def test_ac3_current_flips_last_and_manifest_records_provenance():
    store = store_with(build())
    version = go(store)
    assert store.puts[-1] == ix.CURRENT
    assert store.puts.index(f"index/{version}/manifest.json") < len(store.puts) - 1
    m = ix.read_manifest(store, version)
    assert (m.edition, m.embedding_model) == (EDITION, EMBED)
    assert len(m.pdf_sha256) == 64 and version.startswith(m.pdf_sha256)


def test_ac4_embedding_model_mismatch_refused_before_any_write():
    store = store_with(build())
    with pytest.raises(ing.IngestError, match="EMBEDDING_MODEL_ID"):
        go(store, model="some-other-model")
    assert store.puts == []


def test_ac5_log_has_counts_and_no_corpus_text(caplog):
    store = store_with(build())
    with caplog.at_level(logging.INFO, logger="archibot.ingest"):
        go(store)
    text = caplog.text
    assert "chunks=5" in text and "outline_coverage=100.0%" in text
    assert "page_label_coverage=100.0%" in text and f"embedding_model={EMBED}" in text
    assert "pg2" not in text and "w2x1" not in text


def test_ac6_retention_keeps_last_three_after_flip():
    store = store_with(build())
    clock = FakeClock()
    versions = []
    for i in range(5):
        clock.advance(60)
        versions.append(go(store, clock=clock, edition=f"ed{i}"))
    present = {n.split("/")[1] for n in store.list("index/") if n.count("/") >= 2}
    assert present == set(versions[-3:])
    assert ix.current_version(store) == versions[-1]


def test_idempotent_rerun_writes_nothing():
    store = store_with(build())
    v = go(store)
    n = len(store.puts)
    assert go(store) == v and len(store.puts) == n


def test_busy_is_retried_with_backoff_then_succeeds():
    from archibot.models import ModelFailure

    clock = FakeClock()
    client, tr = make_client({EMBED: [ModelFailure("rate"), OK]}, clock)
    store = store_with(build())
    go(store, client=client, clock=clock)
    assert tr.count(EMBED) == 2 and ix.current_version(store)


def test_429_from_the_real_sdk_error_class_backs_off_and_succeeds():
    # Real google-genai error through GenaiTransport (no fabricated ModelFailure):
    # a ModuleNotFoundError here would kill ingest on its first 429 (#47).
    from types import SimpleNamespace

    from google.genai import errors

    from archibot.models import GenaiTransport, ModelClient

    calls = []

    def embed_content(**kw):
        calls.append(kw)
        if len(calls) == 1:
            raise errors.ClientError(
                429, {"error": {"code": 429, "status": "RESOURCE_EXHAUSTED"}}
            )
        vec = SimpleNamespace(values=[1.0] + [0.0] * 767)
        return SimpleNamespace(embeddings=[vec] * len(kw["contents"]))

    clock = FakeClock()
    sdk = SimpleNamespace(models=SimpleNamespace(embed_content=embed_content))
    client = ModelClient(GenaiTransport(sdk), "p", "f", EMBED, now=clock)
    store = store_with(build())
    go(store, client=client, clock=clock)
    assert len(calls) == 2 and ix.current_version(store)


def test_busy_beyond_bounded_wait_fails_and_keeps_progress(monkeypatch):
    from archibot.models import ModelFailure

    monkeypatch.setattr(ing, "EMBED_BATCH", 3)  # 5 chunks -> 2 batches
    clock = FakeClock()
    # first batch ok, then the model stays unavailable
    client, tr = make_client({EMBED: [OK, ModelFailure("quota")]}, clock)
    store = store_with(build())
    with pytest.raises(ing.IngestError, match="busy"):
        go(store, client=client, clock=clock)
    assert not store.get(ix.CURRENT)
    assert len(store.list("work/")) == 1  # batch 0 persisted
    # rerun resumes: only the unfinished batch is embedded
    client2, tr2 = make_client(clock=clock)
    clock.advance(24 * 3600)
    go(store, client=client2, clock=clock)
    assert tr2.count(EMBED) == 1
    assert store.list("work/") == []


def test_chunk_batches_never_exceed_100(monkeypatch):
    client, tr = make_client()
    store = FakeStore()
    texts = [f"t{i}" for i in range(250)]
    ing.embed_with_resume(store, client, "k", texts)
    assert len(store.list("work/k/")) == 3


def test_main_exits_nonzero_on_failure(monkeypatch, caplog):
    monkeypatch.delenv("CORPUS_BUCKET", raising=False)
    assert ing.main(["--edition", "x"]) == 1
    assert "CORPUS_BUCKET" in caplog.text


def test_main_requires_edition():
    with pytest.raises(SystemExit) as e:
        ing.main([])
    assert e.value.code != 0


def test_main_unexpected_error_is_nonzero_without_message(monkeypatch, caplog):
    monkeypatch.setenv("CORPUS_BUCKET", "b")
    monkeypatch.setattr(ix, "GcsStore", lambda b: 1 / 0)
    monkeypatch.setattr("archibot.models.from_env", lambda: object())
    assert ing.main(["--edition", "x"]) == 1
    assert "ZeroDivisionError" in caplog.text


def test_config_error_is_nonzero(monkeypatch):
    def boom():
        raise ConfigError("missing env: GEMINI_API_KEY")

    monkeypatch.setenv("CORPUS_BUCKET", "b")
    monkeypatch.setattr("archibot.models.from_env", boom)
    assert ing.main(["--edition", "x"]) == 1


def test_loader_rejects_incomplete_and_wrong_schema():
    store = FakeStore({ix.CURRENT: b"abc-20260101T000000Z"})
    with pytest.raises(ix.IndexLoadError, match="incomplete"):
        ix.load_index(store)
    with pytest.raises(ix.IndexLoadError, match="no current"):
        ix.load_index(FakeStore())


def test_gcs_store_roundtrip_with_fake_bucket():
    class Blob:
        def __init__(self, bucket, name):
            self.b, self.name = bucket, name

        def exists(self):
            return self.name in self.b.d

        def download_as_bytes(self):
            return self.b.d[self.name]

        def upload_from_string(self, data):
            self.b.d[self.name] = data

        def delete(self):
            del self.b.d[self.name]

    class Bucket:
        d: dict = {}

        def blob(self, name):
            return Blob(self, name)

        def list_blobs(self, prefix):
            return [Blob(self, n) for n in self.d if n.startswith(prefix)]

    class Client:
        def bucket(self, name):
            return Bucket()

    s = ix.GcsStore("b", client=Client())
    assert s.get("x") is None
    s.put("a/x", b"1")
    assert s.get("a/x") == b"1" and s.list("a/") == ["a/x"]
    s.delete("a/x")
    assert s.list("a/") == []


# ---- QA follow-ups F1-F8 ----


def test_f2_pages_before_first_label_range_are_not_cited_as_page_1():
    store = store_with(build(label_from=1, extra=13))  # 1 of 20 pages unlabelled
    idx = ix.load_index(store, go(store))
    assert not any("pg0 " in c.text + " " for c in idx.chunks)
    assert all(c.page_start != "1" or "pg2" in c.text for c in idx.chunks)
    assert idx.manifest.page_label_coverage == 0.95


def test_f2_too_many_unlabelled_pages_fails_naming_physical_pages():
    store = store_with(build(label_from=1))  # 1 of 7 > 10%
    with pytest.raises(ing.IngestError, match=r"first physical pages: 1\)"):
        go(store)
    assert store.puts == []


def test_f2_unlabelled_pages_are_logged_via_coverage(caplog):
    store = store_with(build(label_from=1, extra=13))
    with caplog.at_level(logging.INFO, logger="archibot.ingest"):
        go(store)
    assert "page_label_coverage=95.0%" in caplog.text


def test_f3_prune_ignores_foreign_folders():
    store = store_with(build())
    clock = FakeClock()
    store.put("index/old-backup/chunks.jsonl", b"x")
    store.put("index/nodash/x", b"x")
    versions = []
    for i in range(4):
        clock.advance(60)
        versions.append(go(store, clock=clock, edition=f"ed{i}"))
    present = {n.split("/")[1] for n in store.list("index/") if n.count("/") >= 2}
    assert present == set(versions[-3:]) | {"old-backup", "nodash"}


def test_f4_entries_sharing_a_page_keep_both_titles():
    ex = ing.extract(build(same_page=True))
    assert ex.merged == 2  # Chapter One+1.1 on p.2, 1.2+1.3 on p.3
    s = {x.section: x.chapter for x in ex.sections}
    assert s["1.2 Beta / 1.3 Delta"] == "Chapter One"
    assert s["1.1 Alpha"] == "Chapter One"  # chapter heading not repeated in section


def test_f4_merged_count_is_logged(caplog):
    store = store_with(build(same_page=True))
    with caplog.at_level(logging.INFO, logger="archibot.ingest"):
        go(store)
    assert "merged_outline_entries=" in caplog.text
    assert "text_page_coverage=100.0%" in caplog.text


def test_f5_busy_wall_clock_cap_and_honest_message():
    clock = FakeClock()
    from archibot.models import ModelFailure

    client, _ = make_client({EMBED: [ModelFailure("quota")]}, clock)
    store = store_with(build())
    with pytest.raises(ing.IngestError) as e:
        go(store, client=client, clock=clock)
    assert "nothing was embedded" in str(e.value)
    assert "progress is saved" not in str(e.value)
    assert (clock() - FakeClock()()).total_seconds() <= ing.BUSY_MAX_ELAPSED_S


def test_f6_non_finite_embeddings_rejected_before_any_write(monkeypatch):
    store = store_with(build())
    client, _ = make_client()
    monkeypatch.setattr(
        client, "embed", lambda texts, **k: [[float("nan"), 1.0] for _ in texts]
    )
    with pytest.raises(ing.IngestError, match="non-finite"):
        go(store, client=client)
    assert ix.CURRENT not in store.objects
    assert not any(n.startswith("index/") for n in store.objects)


def test_f1_length_mismatch_rejected(monkeypatch):
    store = store_with(build())
    client, _ = make_client()
    vecs = iter([[1.0, 0.0]] + [[1.0, 0.0, 0.0]] * 10)
    monkeypatch.setattr(client, "embed", lambda texts, **k: [next(vecs) for _ in texts])
    with pytest.raises(ing.IngestError, match="inconsistent"):
        go(store, client=client)


def test_f1_manifest_dims_from_vectors_and_loader_checks_length():
    store = store_with(build())
    idx = ix.load_index(store, go(store))
    assert idx.embedding_dims == 2 and idx.embedding_model == EMBED
    v = idx.version
    store.put(
        f"index/{v}/manifest.json",
        idx.manifest.model_copy(update={"embedding_dims": 3})
        .model_dump_json()
        .encode(),
    )
    with pytest.raises(ix.IndexLoadError, match="wrong length"):
        ix.load_index(store)


def test_f1_ingest_embeds_documents_at_shared_dims_normalised():
    from archibot.models import EMBEDDING_DIMS

    client, tr = make_client()
    store = store_with(build())
    idx = ix.load_index(store, go(store, client=client))
    assert set(tr.embed_args) == {(EMBEDDING_DIMS, "document")}
    norm = sum(x * x for x in idx.chunks[0].embedding) ** 0.5
    assert abs(norm - 1) < 1e-4


def test_f8_stale_work_is_cleaned_after_success():
    store = store_with(build())
    store.put("work/stale/00000.json", b"[]")
    go(store)
    assert store.list("work/") == []


@pytest.mark.parametrize("code", [402, 422])
def test_embed_rejected_logs_status_and_model_only(caplog, code):
    from archibot.models import ModelClient, OpenRouterTransport

    secret, key = "SENTINEL-TEXT", "SENTINEL-KEY"
    post = lambda *a: (code, {"error": {"message": f"{secret} {key}"}}, None)  # noqa: E731
    client = ModelClient(OpenRouterTransport(key, post), "p", "f", "baai/bge-m3")
    with caplog.at_level(logging.INFO, logger="archibot.ingest"):
        with pytest.raises(Exception) as e:
            ing.embed_with_resume(FakeStore(), client, "k", [secret])
    assert (
        f"ingest_embed_rejected status={code} model=baai/bge-m3 batch=0" in caplog.text
    )
    assert type(e.value).__name__ == "Rejected"
    for bad in (secret, key):
        assert bad not in caplog.text
