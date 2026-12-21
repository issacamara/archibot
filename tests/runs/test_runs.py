import os
import socket
import threading
import uuid
from datetime import UTC, datetime, timedelta

import pytest

from archivist import index_pins, ingest, runs
from archivist.docstore import CommitExhausted, FirestoreDocStore
from archivist.evaluation import load_bank
from archivist.index_pins import PinRegistry
from archivist.preferences import defaults
from tests.fake_docstore import FakeDocStore
from tests.fakes import FakeStore

OWNER, OTHER = "owner@example.com", "intruder@example.com"
BANK = load_bank()
ALL = [q.id for q in BANK.items]
EMULATOR = os.environ.get("FIRESTORE_EMULATOR_HOST", "")
V1, V2 = "a" * 64 + "-20261201T000000Z", "b" * 64 + "-20261202T000000Z"


def _emulator_up():
    try:
        host, port = EMULATOR.rsplit(":", 1)
        socket.create_connection((host, int(port)), timeout=0.5).close()
        return True
    except (ValueError, OSError):
        return False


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
def docs(request):
    if request.param == "fake":
        return FakeDocStore()
    return FirestoreDocStore(f"test-{uuid.uuid4().hex[:12]}")  # isolated project


class Env:
    def __init__(self, docs):
        self.docs, self.current = docs, V1
        self.t = datetime(2026, 12, 1, tzinfo=UTC)
        self.ids = iter(f"run{i:03d}" for i in range(1000))
        self.svc = runs.RunService(
            docs, BANK, lambda: self.current, self._now, lambda: next(self.ids)
        )
        self.pins = PinRegistry(docs)
        self.prefs = defaults(ALL)

    def _now(self):
        self.t += timedelta(seconds=1)
        return self.t

    def start(self, key="k1", ids=None, owner=OWNER, **kw):
        return self.svc.start(
            owner,
            key,
            kw.get("bank_version", BANK.bank_version),
            ALL[:3] if ids is None else ids,
            kw.get("answer_model", self.prefs.answer_model),
            kw.get("judge_model", self.prefs.judge_model),
            kw.get("settings", self.prefs),
        )


@pytest.fixture
def env(docs):
    return Env(docs)


def answer(env, run, version=V1, **kw):
    return {
        "stage": "answer",
        "response_type": "answer",
        "text": "A",
        "citations": ["c1"],
        "retrieved": [
            {"passage_id": "c1", "score": 0.9},
            {"passage_id": "c2", "score": 0.5},
        ],
        "index_version": version,
        "requested_model": "m",
        "actual_model": "m",
        **kw,
    }


# AC-1: snapshots ---------------------------------------------------------------------


def test_start_snapshots_settings_questions_and_index(env):
    run = env.start(ids=["Q02", "Q01"])
    assert run["state"] == "queued" and run["index_version"] == V1
    assert run["question_ids"] == ["Q02", "Q01"]
    assert run["completed"] == 0 and run["pending"] == 2
    cfg = run["configuration"]
    assert cfg["answer_model"] == env.prefs.answer_model
    assert cfg["settings_version"] == 0 and cfg["free_fallbacks"] == list(
        env.prefs.free_fallbacks
    )
    item = env.svc.get_item(OWNER, run["id"], "Q01")
    assert item["question"] == BANK.select(["Q01"])[0].model_dump(
        mode="json", exclude_none=True
    )
    assert item["stage"] == "answer" and item["attempts"] == []


def test_snapshot_is_immutable_after_settings_bank_and_index_change(env):
    run = env.start()
    before = (env.svc.get(OWNER, run["id"]), env.svc.get_item(OWNER, run["id"], "Q01"))
    env.prefs = env.prefs.model_copy(
        update={"answer_model": "x/y", "free_fallbacks": [], "version": 9}
    )
    env.current = V2
    after = (env.svc.get(OWNER, run["id"]), env.svc.get_item(OWNER, run["id"], "Q01"))
    assert before == after and after[0]["index_version"] == V1


@pytest.mark.parametrize(
    "kw",
    [
        {"ids": []},
        {"ids": ["Q01", "Q01"]},
        {"ids": ["Q99"]},
        {"bank_version": "stale"},
        {"key": ""},
    ],
)
def test_invalid_start_is_rejected_without_side_effects(env, kw):
    with pytest.raises(runs.InvalidInput):
        env.start(**kw)
    assert env.svc.list(OWNER)["runs"] == []
    assert env.pins.claim([V1]) == [V1]  # nothing was pinned


def test_start_without_a_current_index_conflicts(env):
    env.current = None
    with pytest.raises(runs.StateConflict):
        env.start()


# idempotency and the single active slot ----------------------------------------------


def test_same_key_and_body_returns_the_same_run_changed_body_conflicts(env):
    a = env.start()
    assert env.start()["id"] == a["id"]
    assert len(env.svc.list(OWNER)["runs"]) == 1
    with pytest.raises(runs.IdempotencyConflict):
        env.start(ids=ALL[:4])
    with pytest.raises(runs.IdempotencyConflict):
        env.start(answer_model="other/model")


def test_keys_are_per_owner(env):
    a = env.start()
    with pytest.raises(runs.ActiveRunExists):
        env.start(key="k2")
    assert env.start(owner=OTHER)["id"] != a["id"]  # separate owners, separate slots


def test_one_active_run_until_terminal(env):
    a = env.start()
    for state in ("running", "waiting_for_quota_reset", "paused"):
        env.svc.set_state(OWNER, a["id"], state)
        with pytest.raises(runs.ActiveRunExists):
            env.start(key="k2")
    env.svc.set_state(OWNER, a["id"], "running")
    env.svc.set_state(OWNER, a["id"], "completed")
    b = env.start(key="k2")
    assert b["id"] != a["id"]
    env.svc.set_state(OWNER, b["id"], "cancelled")
    with pytest.raises(runs.StateConflict):
        env.svc.set_state(OWNER, b["id"], "running")


def test_completed_with_errors_can_reacquire_the_slot(env):
    a = env.start()
    env.svc.set_state(OWNER, a["id"], "completed_with_errors")
    env.svc.set_state(OWNER, a["id"], "queued")
    with pytest.raises(runs.ActiveRunExists):
        env.start(key="k2")


def test_concurrent_starts_create_one_run(env):
    results, errors = [], []

    def go(key):
        try:
            results.append(env.start(key=key)["id"])
        except runs.ActiveRunExists:
            errors.append(key)

    threads = [threading.Thread(target=go, args=(f"k{i}",)) for i in range(6)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert len(results) == 1 and len(errors) == 5
    assert len(env.svc.list(OWNER)["runs"]) == 1


def test_concurrent_replays_of_one_key_return_one_run(env):
    """The invariant, not 'all six succeed': under contention a loser may exhaust the
    store's commit attempts (a retryable 503 at the API), but there is never more than
    one run, every success names it, and a retry then replays it."""
    results, exhausted, other = [], [], []

    def go():
        try:
            results.append(env.start()["id"])
        except CommitExhausted:
            exhausted.append(1)
        except Exception as e:  # noqa: BLE001 - anything else breaks the invariant
            other.append(repr(e))

    threads = [threading.Thread(target=go) for _ in range(6)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert not other
    assert len(results) + len(exhausted) == 6
    assert len(set(results)) <= 1  # never two runs
    final = env.start()["id"]  # a retry with the same key: the replay, or the first run
    assert set(results) <= {final}
    assert [r["id"] for r in env.svc.list(OWNER)["runs"]] == [final]


# AC-1: owner history -----------------------------------------------------------------


def test_other_owner_cannot_see_or_change_a_run(env):
    run = env.start()
    rid = run["id"]
    env.svc.set_state(OWNER, rid, "completed")
    for call in (
        lambda: env.svc.get(OTHER, rid),
        lambda: env.svc.get_item(OTHER, rid, "Q01"),
        lambda: env.svc.delete(OTHER, rid),
        lambda: env.svc.set_state(OTHER, rid, "running"),
        lambda: env.svc.record_attempt(OTHER, rid, "Q01", answer(env, rid), 0, "judge"),
    ):
        with pytest.raises(runs.NotFound):
            call()
    assert env.svc.list(OTHER) == {"runs": [], "next_cursor": None}
    assert env.svc.get(OWNER, rid)["id"] == rid  # untouched


def test_history_is_newest_first_with_cursor_and_scoped(env):
    ids = []
    for i in range(5):
        r = env.start(key=f"k{i}", ids=ALL[: i + 1])
        env.svc.set_state(OWNER, r["id"], "completed")
        ids.append(r["id"])
    env.start(owner=OTHER)
    page1 = env.svc.list(OWNER, limit=2)
    assert [r["id"] for r in page1["runs"]] == ids[:-3:-1]
    page2 = env.svc.list(OWNER, limit=2, cursor=page1["next_cursor"])
    page3 = env.svc.list(OWNER, limit=2, cursor=page2["next_cursor"])
    got = [r["id"] for p in (page1, page2, page3) for r in p["runs"]]
    assert got == ids[::-1] and page3["next_cursor"] is None
    with pytest.raises(runs.InvalidInput):
        env.svc.list(OWNER, cursor="!!")
    with pytest.raises(runs.InvalidInput):
        env.svc.list(OWNER, limit=0)


# AC-1: evidence ----------------------------------------------------------------------


def test_evidence_is_persisted_and_progress_counts_follow(env):
    run = env.start(ids=["Q01", "Q02"])
    item = env.svc.record_attempt(OWNER, run["id"], "Q01", answer(env, run), 0, "judge")
    assert item["stage"] == "judge" and item["revision"] == 1
    saved = env.svc.get_item(OWNER, run["id"], "Q01")["attempts"][0]
    assert saved["retrieved"][0] == {"passage_id": "c1", "score": 0.9}
    assert saved["index_version"] == V1 and saved["citations"] == ["c1"]
    judge = {
        "stage": "judge",
        "requested_model": "j",
        "actual_model": "j",
        "assessment": {"verdict": "pass"},
    }
    env.svc.record_attempt(OWNER, run["id"], "Q01", judge, 1, "complete")
    view = env.svc.get(OWNER, run["id"])
    assert (view["completed"], view["pending"]) == (1, 1)
    assert len(env.svc.get_item(OWNER, run["id"], "Q01")["attempts"]) == 2


def test_stale_writer_is_fenced(env):
    run = env.start()
    env.svc.record_attempt(OWNER, run["id"], "Q01", answer(env, run), 0, "judge")
    with pytest.raises(runs.StaleWrite):
        env.svc.record_attempt(OWNER, run["id"], "Q01", answer(env, run), 0, "judge")
    assert len(env.svc.get_item(OWNER, run["id"], "Q01")["attempts"]) == 1


def test_evidence_must_use_the_pinned_index_and_known_citations(env):
    run = env.start()
    with pytest.raises(runs.InvalidInput):
        env.svc.record_attempt(
            OWNER, run["id"], "Q01", answer(env, run, version=V2), 0, "judge"
        )
    with pytest.raises(runs.InvalidInput):
        env.svc.record_attempt(
            OWNER, run["id"], "Q01", answer(env, run, citations=["zz"]), 0, "judge"
        )
    with pytest.raises(runs.InvalidInput):
        env.svc.record_attempt(OWNER, run["id"], "Q01", {"stage": "answer"}, 0, "judge")
    with pytest.raises(runs.InvalidInput):
        env.svc.record_attempt(
            OWNER, run["id"], "Q01", answer(env, run, rubric="leak"), 0, "judge"
        )
    # a failed retrieval or generation is recorded separately, with no evidence yet
    failed = {"stage": "answer", "requested_model": "m", "error_kind": "retrieval"}
    item = env.svc.record_attempt(OWNER, run["id"], "Q01", failed, 0, "answer")
    assert item["attempts"][0]["error_kind"] == "retrieval"


def test_cancelled_run_still_accepts_the_outstanding_result(env):
    run = env.start()
    env.svc.set_state(OWNER, run["id"], "cancelled")
    env.svc.record_attempt(OWNER, run["id"], "Q01", answer(env, run), 0, "judge")
    assert env.svc.get_item(OWNER, run["id"], "Q01")["attempts"]


# AC-1: deletion ----------------------------------------------------------------------


def test_delete_requires_a_terminal_run(env):
    run = env.start()
    for state in ("queued", "running", "waiting_for_quota_reset", "paused"):
        env.svc.set_state(OWNER, run["id"], state)
        with pytest.raises(runs.StateConflict):
            env.svc.delete(OWNER, run["id"])
    assert env.svc.get(OWNER, run["id"])["id"] == run["id"]


def test_delete_cascades_and_denies_later_writes(env):
    run = env.start()
    rid = run["id"]
    env.svc.record_attempt(OWNER, rid, "Q01", answer(env, run), 0, "judge")
    env.svc.set_state(OWNER, rid, "completed_with_errors")
    assert env.pins.claim([V1]) == []  # pinned while the run exists
    env.svc.delete(OWNER, rid)
    assert env.docs.find(runs.ITEMS, "run_id", rid) == []
    assert env.svc.list(OWNER)["runs"] == []
    for call in (
        lambda: env.svc.get(OWNER, rid),
        lambda: env.svc.get_item(OWNER, rid, "Q01"),
        lambda: env.svc.record_attempt(OWNER, rid, "Q01", answer(env, run), 1, "judge"),
        lambda: env.svc.set_state(OWNER, rid, "running"),
        lambda: env.svc.delete(OWNER, rid),
    ):
        with pytest.raises(runs.NotFound):
            call()
    assert env.pins.claim([V1]) == [V1]  # reference released
    with pytest.raises(runs.NotFound):
        env.start()  # replay of a deleted run's key does not resurrect it


def test_interrupted_purge_is_recoverable(env, monkeypatch):
    run = env.start()
    env.svc.set_state(OWNER, run["id"], "completed")
    real = env.svc.purge
    monkeypatch.setattr(env.svc, "purge", lambda rid: (_ for _ in ()).throw(OSError()))
    with pytest.raises(OSError):
        env.svc.delete(OWNER, run["id"])
    assert len(env.docs.find(runs.ITEMS, "run_id", run["id"])) == 3  # left behind...
    with pytest.raises(runs.NotFound):  # ...but already hidden and write-denied
        env.svc.get(OWNER, run["id"])
    monkeypatch.setattr(env.svc, "purge", real)
    assert env.svc.purge_tombstoned(OWNER) == 3
    assert env.docs.find(runs.ITEMS, "run_id", run["id"]) == []
    assert env.svc.purge_tombstoned(OWNER) == 0
    with pytest.raises(runs.StateConflict):
        env.svc.purge("never-existed")


def test_deleting_one_run_keeps_another_runs_pin(env):
    a = env.start()
    env.svc.set_state(OWNER, a["id"], "completed")
    b = env.start(key="k2", owner=OTHER)
    env.svc.delete(OWNER, a["id"])
    assert env.pins.claim([V1]) == []  # b still references V1
    env.svc.set_state(OTHER, b["id"], "completed")
    env.svc.delete(OTHER, b["id"])
    assert env.pins.claim([V1]) == [V1]


# AC-2: rotated indexes and cleanup races ---------------------------------------------


def corpus(*versions):
    objs = {f"index/{v}/chunks.jsonl": b"x" for v in versions}
    objs["index/current"] = versions[-1].encode()
    return FakeStore(objs)


def names(store):
    return {n.split("/")[1] for n in store.list("index/") if n.count("/") >= 2}


VERSIONS = [f"{c * 64}-2026120{i}T000000Z" for i, c in enumerate("abcde", 1)]


def test_prune_keeps_a_pinned_index_after_rotation_then_drops_it_on_delete(env):
    env.current = VERSIONS[0]
    run = env.start()
    store = corpus(*VERSIONS)
    assert ingest.prune(store, keep=2, pins=env.pins) == VERSIONS[1:3]
    assert names(store) == {VERSIONS[0], *VERSIONS[3:]}
    assert env.svc.get(OWNER, run["id"])["index_version"] == VERSIONS[0]
    env.svc.set_state(OWNER, run["id"], "completed")
    env.svc.delete(OWNER, run["id"])
    assert ingest.prune(store, keep=2, pins=env.pins) == [VERSIONS[0]]
    assert names(store) == set(VERSIONS[3:])


def test_prune_without_registry_is_unchanged(env):
    store = corpus(*VERSIONS)
    assert ingest.prune(store, keep=2) == VERSIONS[:3]


def test_prune_fails_closed_when_the_registry_is_unavailable():
    class Down:
        def claim(self, versions):
            raise ConnectionError("boom")

    store = corpus(*VERSIONS)
    assert ingest.prune(store, keep=2, pins=Down()) == []
    assert names(store) == set(VERSIONS)


def test_a_claimed_version_cannot_be_pinned_start_rereads_the_current_index(env):
    env.current = VERSIONS[0]
    reads = []

    def read():
        reads.append(1)
        if len(reads) == 1:  # cleanup claims the version right after the first read
            assert env.pins.claim([VERSIONS[0]]) == [VERSIONS[0]]
            return VERSIONS[0]
        return VERSIONS[1]

    svc = runs.RunService(env.docs, BANK, read)
    run = svc.start(OWNER, "k", BANK.bank_version, ["Q01"], "a", "b", env.prefs)
    assert run["index_version"] == VERSIONS[1] and len(reads) == 2


def test_start_gives_up_when_every_index_read_is_claimed(env):
    assert env.pins.claim([V1]) == [V1]
    with pytest.raises(runs.StateConflict):
        env.start()
    assert env.svc.list(OWNER)["runs"] == []


def test_pinned_version_is_not_claimable_and_claims_are_idempotent(env):
    env.start()
    assert env.pins.claim([V1, V2]) == [V2]
    assert env.pins.claim([V2]) == [V2]  # a crashed cleanup can be retried
    env.pins.finish([V2])
    assert env.docs.transact(lambda tx: tx.get(index_pins.COLLECTION, V2)) is None


def test_pinned_reports_references(env):
    assert not env.pins.pinned(V1)
    env.start()
    assert env.pins.pinned(V1)


def test_concurrent_start_and_cleanup_never_lose_the_index(env):
    """Whichever transaction wins, a started run's index is never claimed."""
    for _ in range(8):
        fake = isinstance(env.docs, FakeDocStore)
        e = Env(
            FakeDocStore()
            if fake
            else FirestoreDocStore(f"test-{uuid.uuid4().hex[:12]}")
        )
        out = {}

        def start():
            try:
                out["run"] = e.start()
            except runs.StateConflict:  # cleanup won and the current index is gone
                out["run"] = None

        t1 = threading.Thread(target=start)
        t2 = threading.Thread(target=lambda: out.update(claimed=e.pins.claim([V1])))
        t1.start(), t2.start(), t1.join(), t2.join()
        assert bool(out["claimed"]) != bool(out["run"])  # exactly one side won


def test_firestore_store_raises_commit_exhausted_when_attempts_run_out(monkeypatch):
    """The store's give-up (nothing committed) is a typed error, not a bare ValueError;
    other callback ValueErrors still pass through unchanged."""
    from google.cloud import firestore

    from archivist import docstore

    calls = []

    def exhausted(fn):
        def run(tx):
            calls.append(1)
            raise ValueError("Failed to commit transaction in 20 attempts.")

        return run

    monkeypatch.setattr(firestore, "transactional", exhausted)
    monkeypatch.setattr(docstore.time, "sleep", lambda s: None)
    store = FirestoreDocStore("test-exhausted")
    store._client = type("C", (), {"transaction": lambda self, **kw: object()})()
    with pytest.raises(CommitExhausted):
        store.transact(lambda tx: None)
    assert len(calls) == FirestoreDocStore.OUTER_ATTEMPTS

    def callback_bug(fn):
        def run(tx):
            raise ValueError("bad input")

        return run

    monkeypatch.setattr(firestore, "transactional", callback_bug)
    with pytest.raises(ValueError, match="bad input"):
        store.transact(lambda tx: None)
