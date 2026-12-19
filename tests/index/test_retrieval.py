import json
import logging
import time

import numpy as np
import pytest
from fastapi.testclient import TestClient

from archibot import index as ix
from archibot.api import Settings, create_app
from archibot.models import EMBEDDING_DIMS
from tests.fakes import FakeStore

MODEL = "embed-model"
SECRET = "SECRET-CORPUS-TEXT"  # noqa: S105


def unit(i, dims=4):
    v = [0.0] * dims
    v[i] = 1.0
    return v


def make_store(vectors, dims=4, model=MODEL, manifest_dims=None, text=SECRET):
    ver = "abc-20260101T000000Z"
    chunks = [
        ix.Chunk(
            id=f"c{i:05d}", chapter="Ch", section=f"S{i}", page_start="1",
            page_end="2", text=f"{text} {i}", embedding=v,
        ).model_dump_json()
        for i, v in enumerate(vectors)
    ]  # fmt: skip
    man = ix.Manifest(
        schema_version=1, edition="2nd", pdf_sha256="abc", embedding_model=model,
        embedding_dims=manifest_dims or dims, chunk_count=len(chunks), pages=2,
        outline_coverage=1.0, page_label_coverage=1.0, created_utc="20260101T000000Z",
    )  # fmt: skip
    return FakeStore(
        {
            ix.CURRENT: ver.encode(),
            f"index/{ver}/manifest.json": man.model_dump_json().encode(),
            f"index/{ver}/chunks.jsonl": "\n".join(chunks).encode(),
        }
    )


def retriever(vectors, dims=4):
    return ix.Retriever(ix.load_index(make_store(vectors, dims)))


def client(store, dims=4, **kw):
    app = create_app(
        Settings(frozenset({"a@x.com"})), store=store, embedding_model=MODEL,
        embedding_dims=dims, build="sha123", **kw,
    )  # fmt: skip
    return TestClient(app)


# AC-1 /health
def test_ac1_healthz_200_with_fixture_index():
    with client(make_store([unit(0), unit(1)])) as c:
        r = c.get("/health")  # no IAP header: exempt
    assert r.status_code == 200
    assert r.json() == {
        "status": "ok", "index_version": "abc-20260101T000000Z", "build": "sha123",
        "edition": "2nd", "chunk_count": 2, "embedding_model": MODEL,
    }  # fmt: skip
    assert SECRET not in r.text


@pytest.mark.parametrize(
    "store,reason",
    [
        (FakeStore(), "no_index"),
        (FakeStore({ix.CURRENT: b"v1"}), "invalid_index"),
        (make_store([unit(0)], model="other"), "embedding_mismatch"),
        (make_store([unit(0)], manifest_dims=8), "embedding_mismatch"),
    ],
)
def test_ac1_healthz_503_reason_only(store, reason, caplog):
    caplog.set_level(logging.INFO)
    with client(store) as c:
        r = c.get("/health")
    assert r.status_code == 503
    assert r.json() == {"status": "not_ready", "reason": reason}
    assert SECRET not in r.text + caplog.text


def test_healthz_503_before_load_without_lifespan():
    r = TestClient(create_app(Settings(frozenset()), store=FakeStore())).get("/health")
    assert r.status_code == 503 and r.json()["reason"] == "loading"


def test_corrupt_chunk_and_manifest_unhealthy_and_log_has_no_text(caplog):
    caplog.set_level(logging.INFO)
    s = make_store([unit(0)])
    ver = ix.current_version(s)
    s.objects[f"index/{ver}/chunks.jsonl"] = f'{{"id": 1, "text": "{SECRET}"}}'.encode()
    with client(s) as c:
        assert c.get("/health").json()["reason"] == "invalid_index"
    s2 = make_store([unit(0)])
    s2.objects[f"index/{ver}/manifest.json"] = b"{not json"
    with client(s2) as c:
        assert c.get("/health").status_code == 503
    s3 = make_store([unit(0), unit(1)])
    s3.objects[f"index/{ver}/chunks.jsonl"] = s3.objects[
        f"index/{ver}/chunks.jsonl"
    ].splitlines()[0]  # partial chunks
    with client(s3) as c:
        assert c.get("/health").status_code == 503
    assert SECRET not in caplog.text


def test_store_error_keeps_process_up(caplog):
    class Boom(FakeStore):
        def get(self, name):
            raise RuntimeError(SECRET)

    with client(Boom()) as c:
        r = c.get("/health")
    assert r.json() == {"status": "not_ready", "reason": "load_error"}
    assert SECRET not in caplog.text


def test_mismatch_logged_clearly(caplog):
    caplog.set_level(logging.ERROR)
    with client(make_store([unit(0)], model="old-model")) as c:
        c.get("/health")
    assert "index_mismatch" in caplog.text and "old-model" in caplog.text


def test_healthz_exempt_from_guards_and_api_still_guarded():
    with client(make_store([unit(0)])) as c:
        assert c.post("/health", content="x").status_code == 405
        assert (
            c.get("/health", headers={"Origin": "https://evil.test"}).status_code == 200
        )
        assert c.get("/api/ask").status_code == 403


def test_loader_compares_model_and_dims():
    s = make_store([unit(0)])
    with pytest.raises(ix.IndexMismatch):
        ix.load_index(s, embedding_model="x", embedding_dims=4)
    with pytest.raises(ix.IndexMismatch):
        ix.load_index(s, embedding_model=MODEL, embedding_dims=768)
    assert ix.load_index(s, embedding_model=MODEL, embedding_dims=4).version


# AC-2 top_k
def test_ac2_top_k_descending_cosine_known_vector():
    r = retriever([[1, 0, 0, 0], [0.6, 0.8, 0, 0], [0, 1, 0, 0], [-1, 0, 0, 0]])
    hits = r.top_k([1, 0.2, 0, 0], 3)
    assert [h.passage.id for h in hits] == ["c00000", "c00001", "c00002"]
    assert hits[0].score == pytest.approx(1 / np.sqrt(1.04), abs=1e-5)
    assert [h.score for h in hits] == sorted((h.score for h in hits), reverse=True)
    assert hits[0].passage.section == "S0" and not hasattr(hits[0].passage, "embedding")


def test_k_bounds():
    r = retriever([unit(0), unit(1), unit(2)])
    assert r.top_k(unit(0), 0) == []
    assert len(r.top_k(unit(0), 1)) == 1
    assert len(r.top_k(unit(0), 99)) == 3
    with pytest.raises(ValueError):
        r.top_k(unit(0), -1)


def test_ties_are_stable_in_index_order():
    r = retriever([unit(0)] * 3 + [unit(1)])
    assert [h.passage.id for h in r.top_k(unit(0), 4)] == [
        "c00000", "c00001", "c00002", "c00003",
    ]  # fmt: skip


def test_bad_queries_raise_clear_errors():
    r = retriever([unit(0)])
    for bad in ([0, 0, 0, 0], [1, 0, 0], [float("nan"), 0, 0, 0], [[1, 0, 0, 0]]):
        with pytest.raises(ValueError):
            r.top_k(bad, 1)


def test_unnormalised_query_and_zero_stored_row():
    r = retriever([unit(0), [0, 0, 0, 0]])
    hits = r.top_k([5, 0, 0, 0], 2)
    assert hits[0].score == pytest.approx(1.0) and hits[1].score == 0.0


def test_empty_index_returns_nothing():
    r = ix.Retriever(ix.load_index(make_store([], dims=4)))
    assert r.top_k(unit(0), 3) == []


# AC-3 startup time and memory
def test_ac3_startup_under_10s_with_fixture_and_realistic_size():
    rng = np.random.default_rng(0)
    v = rng.normal(size=(300, EMBEDDING_DIMS))
    v = (v / np.linalg.norm(v, axis=1, keepdims=True)).round(5).tolist()
    store = make_store(v, dims=EMBEDDING_DIMS)
    t = time.perf_counter()
    with client(store, dims=EMBEDDING_DIMS) as c:
        assert c.get("/health").status_code == 200
    assert time.perf_counter() - t < 10
    assert c.app.state.index.retriever.matrix.dtype == np.float32
    json.dumps(c.get("/health").json())


def test_duplicate_chunk_ids_rejected():
    s = make_store([unit(0), unit(1)])
    ver = ix.current_version(s)
    key = f"index/{ver}/chunks.jsonl"
    first = s.objects[key].splitlines()[0]
    s.objects[key] = first + b"\n" + first
    with pytest.raises(ix.IndexLoadError, match="duplicate"):
        ix.load_index(s)
    with client(s) as c:
        assert c.get("/health").json()["reason"] == "invalid_index"


def test_get_and_get_many_by_id():
    r = retriever([unit(0), unit(1), unit(2)])
    assert r.get("c00001").section == "S1" and r.get("nope") is None
    assert [p.id for p in r.get_many(["c00002", "zzz", "c00000"])] == [
        "c00002",
        "c00000",
    ]
    assert r.get_many([]) == []


def test_overflowing_norms_rejected():
    r = retriever([unit(0)])
    with pytest.raises(ValueError):
        r.top_k([1e38, 1e38, 0, 0], 1)
    with pytest.raises(ix.IndexLoadError):
        retriever([[1e38, 1e38, 0, 0]])
    s = make_store([[1e38, 1e38, 0, 0]])
    with client(s) as c:
        assert c.get("/health").json()["reason"] == "invalid_index"
