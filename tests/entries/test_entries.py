import json
import os
import re
import socket
import uuid
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from archibot import entries
from archibot.api import Settings, create_app
from archibot.index import IndexState, Passage
from tests.fakes import FakeEntryStore

OWNER = "owner@example.com"
IAP = {"X-Goog-Authenticated-User-Email": f"accounts.google.com:{OWNER}"}
P = [
    Passage(
        id="c1",
        chapter="Chapter 3",
        section="Activities",
        page_start="78",
        page_end="78",
        text="T1",
    ),
    Passage(
        id="c2",
        chapter="Chapter 3",
        section="Activities",
        page_start="79",
        page_end="79",
        text="T2",
    ),
    Passage(
        id="c3",
        chapter="Chapter 5",
        section="Roles",
        page_start="iv",
        page_end="iv",
        text="T3",
    ),
]
RETRIEVER = SimpleNamespace(
    get_many=lambda ids: [
        p for i in ids if (p := next((x for x in P if x.id == i), None))
    ]
)
BODY = {"question": "Q?", "answer": "A.", "citation_ids": ["c1", "c2"]}
EMULATOR = os.environ.get("FIRESTORE_EMULATOR_HOST", "")


def _emulator_up():
    try:
        host, port = EMULATOR.rsplit(":", 1)
        socket.create_connection((host, int(port)), timeout=0.5).close()
        return True
    except (ValueError, OSError):
        return False


class Firestore:
    """Real FirestoreStore on the emulator, in a unique collection-clean state."""

    def __new__(cls):
        store = entries.FirestoreStore("test-archibot")
        for d in store._col.stream():
            d.reference.delete()
        return store


@pytest.fixture(
    params=[
        "fake",
        pytest.param(
            "emulator",
            marks=pytest.mark.skipif(
                not _emulator_up(), reason="Firestore emulator not running"
            ),
        ),
    ]
)
def store(request):
    return FakeEntryStore() if request.param == "fake" else Firestore()


@pytest.fixture
def client(store):
    app = create_app(Settings(frozenset({OWNER})), entry_store=store)
    app.state.index = IndexState("loaded", "", RETRIEVER)
    return TestClient(app, raise_server_exceptions=False)


def post(c, **kw):
    return c.post("/api/entries", headers=IAP, json={**BODY, **kw})


# AC-1
def test_save_stores_exactly_resolved_citation_and_timestamps(client, store):
    r = post(client)
    assert r.status_code == 201
    e = r.json()
    assert re.fullmatch(r"[0-9a-f]{32}", e["id"])
    assert e["citation"] == [
        {
            "chapter": "Chapter 3",
            "section": "Activities",
            "page": "78",
            "chunk_ids": ["c1"],
        },
        {
            "chapter": "Chapter 3",
            "section": "Activities",
            "page": "79",
            "chunk_ids": ["c2"],
        },
    ]
    assert re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\.\d{3}Z", e["created_at"])
    assert e["created_at"] == e["updated_at"]
    doc = next(d for d in store.list(10) if d["id"] == e["id"])
    assert {k: v for k, v in doc.items() if k != "id"} == {
        "question": "Q?",
        "answer": "A.",
        "citation": e["citation"],
        "created_at": doc["created_at"],
        "updated_at": doc["created_at"],
        "schema_version": 1,
    }
    assert (
        doc["created_at"].astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3]
        == e["created_at"][:-1]
    )


def test_save_trims_dedupes_and_groups_citations(client):
    e = post(client, question="  Q?  ", citation_ids=["c3", "c1", "c3", "c2"]).json()
    assert e["question"] == "Q?"
    assert [c["chunk_ids"] for c in e["citation"]] == [["c3"], ["c1"], ["c2"]]
    assert e["citation"][0]["page"] == "iv"


def test_client_supplied_citation_text_is_rejected(client):
    r = post(client, citation=[{"chapter": "X"}])
    assert r.status_code == 400


# AC-2
@pytest.mark.parametrize(
    "kw",
    [
        {"citation_ids": ["nope"]},
        {"citation_ids": ["c1", "nope"]},
        {"citation_ids": []},
        {"citation_ids": [f"c{i}" for i in range(21)]},
        {"question": "  "},
        {"answer": ""},
    ],
)
def test_invalid_create_is_400_and_stores_nothing(client, store, kw):
    r = post(client, **kw)
    assert r.status_code == 400 and r.json()["error"] == "validation"
    assert store.list(10) == []


def test_index_not_ready_is_503_and_stores_nothing(store):
    app = create_app(Settings(frozenset({OWNER})), entry_store=store)
    r = post(TestClient(app))
    r = TestClient(app).post("/api/entries", headers=IAP, json=BODY)
    assert r.status_code == 503 and r.json()["error"] == "not_ready"
    assert store.list(10) == []


# AC-3
def test_patch_edits_fields_keeps_citation_and_bumps_updated_at(client):
    e = post(client).json()
    r = client.patch(f"/api/entries/{e['id']}", headers=IAP, json={"answer": "  New  "})
    assert r.status_code == 200
    u = r.json()
    assert u["answer"] == "New" and u["question"] == "Q?"
    assert u["citation"] == e["citation"] and u["created_at"] == e["created_at"]
    assert u["updated_at"] >= e["updated_at"]
    assert client.get("/api/entries", headers=IAP).json()[0] == u


@pytest.mark.parametrize(
    "body",
    [
        {"citation": []},
        {"citation_ids": ["c1"]},
        {"answer": " "},
        {"question": ""},
        {},
        {"answer": None},
    ],
)
def test_patch_rejects_bad_bodies_and_changes_nothing(client, body):
    e = post(client).json()
    r = client.patch(f"/api/entries/{e['id']}", headers=IAP, json=body)
    assert r.status_code == 400 and r.json()["error"] == "validation"
    assert client.get("/api/entries", headers=IAP).json() == [e]


def test_patch_over_length_is_400(client):
    e = post(client).json()
    assert (
        client.patch(
            f"/api/entries/{e['id']}", headers=IAP, json={"question": "q" * 2001}
        ).status_code
        == 400
    )


def test_patch_unknown_id_404(client):
    r = client.patch(
        f"/api/entries/{uuid.uuid4().hex}", headers=IAP, json={"answer": "x"}
    )
    assert r.status_code == 404 and r.json()["error"] == "not_found"


# AC-4
def test_delete_removes_document_then_404(client, store):
    e = post(client).json()
    assert client.delete(f"/api/entries/{e['id']}", headers=IAP).status_code == 204
    assert client.get("/api/entries", headers=IAP).json() == []
    assert store.list(10) == []
    r = client.delete(f"/api/entries/{e['id']}", headers=IAP)
    assert r.status_code == 404 and r.json()["error"] == "not_found"


def test_delete_unknown_id_404(client):
    assert (
        client.delete(f"/api/entries/{uuid.uuid4().hex}", headers=IAP).status_code
        == 404
    )


@pytest.mark.parametrize(
    "bad", ["1", "..", "%2e%2e", "a/b", "%2F", "A" * 32, "x" * 200, "a b", "%00"]
)
def test_odd_ids_are_404_without_touching_the_store(store, bad):
    store.fail = RuntimeError("must not be called")
    app = create_app(Settings(frozenset({OWNER})), entry_store=store)
    c = TestClient(app, raise_server_exceptions=False)
    for r in (
        c.delete(f"/api/entries/{bad}", headers=IAP),
        c.patch(f"/api/entries/{bad}", headers=IAP, json={"answer": "x"}),
    ):
        assert r.status_code in (404, 405)


def test_edit_after_delete_race_is_404(client):
    e = post(client).json()
    assert client.delete(f"/api/entries/{e['id']}", headers=IAP).status_code == 204
    assert (
        client.patch(
            f"/api/entries/{e['id']}", headers=IAP, json={"answer": "x"}
        ).status_code
        == 404
    )
    assert client.get("/api/entries", headers=IAP).json() == []  # not resurrected


# AC-5
@pytest.mark.parametrize("n", [0, 1, 3])
def test_list_newest_first(client, n):
    ids = [post(client, question=f"Q{i}").json()["id"] for i in range(n)]
    got = client.get("/api/entries", headers=IAP).json()
    assert [e["question"] for e in got] == [f"Q{i}" for i in reversed(range(n))]
    assert {e["id"] for e in got} == set(ids)
    assert all(
        datetime.fromisoformat(e["created_at"].replace("Z", "+00:00")) for e in got
    )


def test_list_order_by_created_at_not_insertion(store):
    t = datetime(2026, 1, 1, tzinfo=UTC)
    for i, name in enumerate(["b", "c", "a"]):  # inserted out of order
        store.create(
            uuid.uuid4().hex,
            {
                "question": name,
                "answer": "a",
                "citation": [],
                "created_at": t + timedelta(days=[1, 2, 0][i]),
                "updated_at": t,
                "schema_version": 1,
            },
        )
    assert [d["question"] for d in store.list(10)] == ["c", "b", "a"]


def test_list_has_a_limit(store):
    t = datetime(2026, 1, 1, tzinfo=UTC)
    for i in range(3):
        store.create(
            uuid.uuid4().hex,
            {
                "question": "q",
                "answer": "a",
                "citation": [],
                "created_at": t + timedelta(seconds=i),
                "updated_at": t,
                "schema_version": 1,
            },
        )
    assert len(store.list(2)) == 2


# failure handling
@pytest.mark.parametrize("call", ["list", "create", "update", "delete"])
def test_store_failure_is_500_envelope_without_leaking(call, capfd):
    store = FakeEntryStore()
    app = create_app(Settings(frozenset({OWNER})), entry_store=store)
    app.state.index = IndexState("loaded", "", RETRIEVER)
    client = TestClient(app, raise_server_exceptions=False)
    e = post(client).json()
    store.fail = RuntimeError("SECRET-FIRESTORE-DETAIL Q? A.")
    i = e["id"]
    r = {
        "list": lambda: client.get("/api/entries", headers=IAP),
        "create": lambda: post(client, question="SECRET-QUESTION"),
        "update": lambda: client.patch(
            f"/api/entries/{i}", headers=IAP, json={"answer": "SECRET-ANSWER"}
        ),
        "delete": lambda: client.delete(f"/api/entries/{i}", headers=IAP),
    }[call]()
    assert r.status_code == 500 and r.json()["error"] == "internal"
    assert "SECRET" not in r.text
    out = capfd.readouterr()
    assert "SECRET" not in out.out + out.err


def test_logs_carry_no_entry_text(client, capfd):
    post(client, question="UNIQUE-Q-TEXT", answer="UNIQUE-A-TEXT")
    out = capfd.readouterr().out
    assert "UNIQUE" not in out
    assert all(
        json.loads(line)["path"] for line in out.splitlines() if line.startswith("{")
    )


def test_non_owner_is_forbidden(client):
    r = client.get(
        "/api/entries",
        headers={
            "X-Goog-Authenticated-User-Email": "accounts.google.com:evil@example.com"
        },
    )
    assert r.status_code == 403
