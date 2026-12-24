"""Shared Firestore usage counters and Ask fallback (issue #92, AC-1, AC-2).

Fixtures only: no network, keys or Firestore; the Firestore store runs against a fake
client that serialises transactions."""

import json
import threading
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from archibot import quota, routed
from archibot.api import Settings, create_app
from archibot.catalog import Catalog
from archibot.index import IndexState
from archibot.models import ModelClient, ModelFailure, OpenRouterTransport
from archibot.preferences import (
    DEFAULT_ANSWER_MODEL,
    defaults,
)
from archibot.quota import QuotaExhausted, UsageCounters
from archibot.selection import plan
from tests.answer.test_ask import IAP, OWNER, passages
from tests.fakes import (
    FakeCatalogStore,
    FakeClock,
    FakePreferenceStore,
)
from tests.test_model_catalog import FALLBACK, PAID, Fetcher, listing, prefs
from tests.usage_fakes import FakeUsageStore

DAY = datetime(2026, 12, 1, 12, 0, tzinfo=UTC)


def counters(total=200, evaluation=150, store=None, now=DAY):
    moment = [now]
    c = UsageCounters(store or FakeUsageStore(), total, evaluation, lambda: moment[0])
    return c, moment


# --- AC-1: transactional UTC counters, evaluation capped at 150 of 200 ------------
def test_evaluation_stops_at_150_and_interactive_keeps_50():
    c, _ = counters()
    for _ in range(150):
        c.reserve("evaluation")
    with pytest.raises(QuotaExhausted) as e:
        c.reserve("evaluation")
    assert e.value.scope == "evaluation"
    for _ in range(50):  # the reserved 50 are still available to Ask
        c.reserve("interactive")
    with pytest.raises(QuotaExhausted):
        c.reserve("interactive")
    assert c.used() == {"total": 200, "interactive": 50, "evaluation": 150}


def test_evaluation_cannot_exceed_total_when_ask_used_more():
    c, _ = counters()
    for _ in range(120):
        c.reserve("interactive")
    for _ in range(80):
        c.reserve("evaluation")
    with pytest.raises(QuotaExhausted):
        c.reserve("evaluation")
    assert c.used()["total"] == 200


def test_reset_at_utc_midnight_and_counts_are_per_day():
    c, now = counters(total=2, evaluation=1)
    c.reserve("evaluation")
    now[0] = datetime(2026, 12, 1, 23, 59, 59, tzinfo=UTC)
    with pytest.raises(QuotaExhausted) as e:
        c.reserve("evaluation")
    assert e.value.resets_at == datetime(2026, 12, 2, tzinfo=UTC)
    now[0] += timedelta(seconds=1)
    c.reserve("evaluation")  # new UTC day, fresh counters
    assert c.used() == {"total": 1, "interactive": 0, "evaluation": 1}


@pytest.mark.parametrize("make", ["memory", "firestore"])
def test_race_at_the_boundary_never_overspends(make, monkeypatch):
    store = FakeUsageStore() if make == "memory" else firestore_store(monkeypatch)
    c, _ = counters(total=20, evaluation=15, store=store)
    results = []

    def worker(scope):
        try:
            c.reserve(scope)
            results.append((scope, True))
        except QuotaExhausted:
            results.append((scope, False))

    threads = [
        threading.Thread(
            target=worker, args=("evaluation" if i % 2 else "interactive",)
        )
        for i in range(60)
    ]
    [t.start() for t in threads]
    [t.join() for t in threads]
    won = [s for s, ok in results if ok]
    assert len(won) == 20 and won.count("evaluation") <= 15
    assert c.used()["total"] == 20


def firestore_store(monkeypatch):
    """quota.FirestoreUsageStore against a fake client with serialised transactions."""
    lock, docs = threading.RLock(), {}

    class Snap:
        def __init__(self, doc):
            self.exists, self._doc = doc is not None, doc

        def to_dict(self):
            return dict(self._doc) if self._doc is not None else None

    class Ref:
        def __init__(self, key):
            self.key = key

        def get(self, transaction=None):
            return Snap(docs.get(self.key))

    class Tx:
        def set(self, ref, doc):
            docs[ref.key] = dict(doc)

    def transactional(fn):
        def run(tx):
            with lock:  # Firestore retries a conflicting transaction: same effect
                return fn(tx)

        return run

    client = SimpleNamespace(
        collection=lambda name: SimpleNamespace(document=lambda d: Ref((name, d))),
        transaction=lambda: Tx(),
    )
    fake_fs = SimpleNamespace(
        transactional=transactional, Client=lambda project=None: client
    )
    monkeypatch.setitem(__import__("sys").modules, "google.cloud.firestore", fake_fs)
    import google.cloud

    monkeypatch.setattr(google.cloud, "firestore", fake_fs, raising=False)
    store = quota.FirestoreUsageStore("p")
    assert ("usage_counters", "2026-12-01") not in docs
    return store


def test_firestore_document_layout(monkeypatch):
    store = firestore_store(monkeypatch)
    assert store.reserve("2026-12-01", "evaluation", 200, 150)
    assert store.read("2026-12-01") == {"total": 1, "interactive": 0, "evaluation": 1}


# --- AC-2: retries, selected and actual IDs, free-only fallback -------------------
class Scripted:
    """Transport stand-in: per model id a list of JSON strings or failures."""

    def __init__(self, script):
        self.script, self.calls = script, []

    def generate(self, model, prompt, schema, timeout):
        self.calls.append(model)
        out = self.script[model].pop(0)
        if isinstance(out, Exception):
            raise out
        return out


def snap(**kw):
    c = Catalog(FakeCatalogStore(), Fetcher(listing()), FakeClock())
    return c.snapshot()


class Schema(routed.BaseModel):
    text: str


OK = json.dumps({"text": "ok"})


def run(script, *, p=None, scope="evaluation", total=200, prepaid=0, **plan_kw):
    p = p or plan("answer", snap(), prefs(**plan_kw))
    c, _ = counters(total=total)
    t = Scripted(script)
    return t, c, lambda: routed.generate(
        t, c, p, "prompt", Schema, scope=scope,
        requested=plan_kw.get("answer_model", DEFAULT_ANSWER_MODEL),
        timeout=5, prepaid=prepaid,
    )  # fmt: skip


def test_selected_model_used_and_counted_once():
    t, c, go = run({DEFAULT_ANSWER_MODEL: [OK]})
    r = go()
    assert (r.requested_model, r.actual_model, r.fallback_reason) == (
        DEFAULT_ANSWER_MODEL, DEFAULT_ANSWER_MODEL, None,
    )  # fmt: skip
    assert c.used()["evaluation"] == 1


def test_failed_attempt_falls_back_to_free_model_and_every_attempt_is_counted():
    t, c, go = run(
        {DEFAULT_ANSWER_MODEL: [ModelFailure("server")], FALLBACK: [OK]},
    )
    r = go()
    assert t.calls == [DEFAULT_ANSWER_MODEL, FALLBACK]
    assert (r.requested_model, r.actual_model, r.fallback_reason) == (
        DEFAULT_ANSWER_MODEL, FALLBACK, "server",
    )  # fmt: skip
    assert c.used()["evaluation"] == 2  # retries and fallbacks count


def test_malformed_output_counts_and_falls_back():
    t, c, go = run({DEFAULT_ANSWER_MODEL: ["not json"], FALLBACK: [OK]})
    assert go().actual_model == FALLBACK and c.used()["evaluation"] == 2


@pytest.mark.parametrize(
    ("reply", "line"),
    [
        (ModelFailure("server", status=502), "kind=server status=502 seconds="),
        (ModelFailure("timeout", status=504), "kind=timeout status=504 seconds="),
        (ModelFailure("timeout"), "kind=timeout status=None seconds="),
        ("SENTINEL not json", "kind=malformed status=None seconds="),
    ],
)
def test_a_failed_attempt_is_logged_even_when_the_fallback_works(reply, line, caplog):
    _, _, go = run({DEFAULT_ANSWER_MODEL: [reply], FALLBACK: [OK]})
    assert go().actual_model == FALLBACK
    assert f"model_failed model={DEFAULT_ANSWER_MODEL} {line}" in caplog.text
    assert caplog.text.count("model_failed") == 1
    assert "SENTINEL" not in caplog.text and "prompt" not in caplog.text


def test_a_rate_limit_keeps_its_own_log_line(caplog):
    _, _, go = run({DEFAULT_ANSWER_MODEL: [ModelFailure("rate")], FALLBACK: [OK]})
    go()
    assert "model_failed" not in caplog.text  # the transport logs rate_limited


def test_fallback_is_free_only_and_paid_is_never_substituted():
    # explicit paid model without opt-in is skipped; only the free fallback is used
    t, c, go = run({FALLBACK: [OK]}, answer_model=PAID)
    r = go()
    assert t.calls == [FALLBACK] and r.fallback_reason == "paid_not_allowed"
    # a paid model that fails is never followed by another paid one
    p = plan("answer", snap(), prefs(answer_model=PAID, paid_opt_in=True))
    assert [x.model_id for x in p.candidates] == [PAID, FALLBACK]
    t, c, go = run(
        {PAID: [ModelFailure("timeout")], FALLBACK: [ModelFailure("rate")]},
        p=p, answer_model=PAID, paid_opt_in=True,
    )  # fmt: skip
    with pytest.raises(routed.AllModelsFailed):
        go()
    assert t.calls == [PAID, FALLBACK]


def test_provider_quota_stops_alternatives_and_is_counted():
    t, c, go = run({DEFAULT_ANSWER_MODEL: [ModelFailure("quota")], FALLBACK: [OK]})
    with pytest.raises(routed.ProviderQuota):
        go()
    assert t.calls == [DEFAULT_ANSWER_MODEL] and c.used()["evaluation"] == 1


def test_shared_allowance_exhaustion_blocks_before_the_provider_call():
    t, c, go = run({DEFAULT_ANSWER_MODEL: [OK]}, total=0)
    with pytest.raises(QuotaExhausted):
        go()
    assert t.calls == []


# --- Ask route: answer_model, selected and actual IDs, 422, 429 -------------------
def ask_app(script, *, limit=200, **pref_overrides):
    transport = OpenRouterTransport("key")
    scripted = Scripted(script)
    transport.generate = scripted.generate
    transport.embed = lambda *a, **k: [[1.0, 0.0, 0.0, 0.0]]
    mc = ModelClient(transport, "p", "f", "embed-model", now=FakeClock())
    prefs_store = FakePreferenceStore()
    stored = defaults(["Q01"]).model_dump() | pref_overrides | {"version": 1}
    prefs_store.docs[OWNER] = stored
    store = FakeUsageStore()
    app = create_app(
        Settings(frozenset({OWNER}), ask_daily_limit=limit),
        model_client=mc,
        catalog=Catalog(FakeCatalogStore(), Fetcher(listing()), FakeClock()),
        preference_store=prefs_store,
        usage_store=store,
    )
    app.state.index = IndexState("loaded", "ok", passages())
    return TestClient(app, raise_server_exceptions=False), scripted, store


def answered(text="a"):
    return json.dumps({"status": "answered_full", "answer": text, "chunk_ids": ["c1"]})


def post(c, **extra):
    body = {"mode": "study", "form": "explanation", "question": "q"} | extra
    return c.post("/api/ask", json=body, headers=IAP)


def test_ask_reports_requested_and_actual_models_on_fallback():
    c, t, store = ask_app(
        {DEFAULT_ANSWER_MODEL: [ModelFailure("server")], FALLBACK: [answered()]}
    )
    r = post(c, answer_model=DEFAULT_ANSWER_MODEL)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["requested_model"] == DEFAULT_ANSWER_MODEL
    assert body["actual_model"] == FALLBACK and body["fallback_reason"] == "server"
    assert "model" not in body and body["status"] == "answered_full"
    # route slot (first attempt) plus the fallback attempt
    day = next(iter(store.days))
    assert store.days[day]["total"] == 2 and store.days[day]["interactive"] == 2


def test_ask_without_fallback_reports_selected_model_only():
    c, t, _ = ask_app({DEFAULT_ANSWER_MODEL: [answered()]})
    body = post(c, answer_model=DEFAULT_ANSWER_MODEL).json()
    assert body["actual_model"] == DEFAULT_ANSWER_MODEL
    assert "fallback_reason" not in body


@pytest.mark.parametrize("model", [PAID, "acme/unknown", "acme/embedder"])
def test_ask_rejects_unusable_or_paid_without_opt_in_when_no_free_fallback(model):
    c, t, store = ask_app({}, free_fallbacks=[])
    r = post(c, answer_model=model)
    assert r.status_code == 422 and r.json()["error"] == "validation"
    assert t.calls == []


@pytest.mark.parametrize(
    ("model", "reason"),
    [(PAID, "paid_not_allowed"), ("acme/unknown", "unknown")],
)
def test_ask_never_substitutes_paid_only_the_free_fallback(model, reason):
    c, t, _ = ask_app({FALLBACK: [answered()]})
    body = post(c, answer_model=model).json()
    assert t.calls == [FALLBACK]
    assert (body["requested_model"], body["actual_model"]) == (model, FALLBACK)
    assert body["fallback_reason"] == reason


def test_ask_allows_paid_only_with_opt_in():
    c, t, _ = ask_app({PAID: [answered()]}, paid_opt_in=True)
    assert post(c, answer_model=PAID).json()["actual_model"] == PAID


def test_ask_429_with_retry_after_when_the_fallback_finds_no_slot():
    c, t, _ = ask_app(
        {DEFAULT_ANSWER_MODEL: [ModelFailure("server")], FALLBACK: [answered()]},
        limit=1,
    )
    r = post(c, answer_model=DEFAULT_ANSWER_MODEL)
    assert r.status_code == 429 and r.json()["error"] == "daily_limit"
    assert int(r.headers["Retry-After"]) >= 1
    assert t.calls == [DEFAULT_ANSWER_MODEL]


def test_ask_counter_is_shared_with_evaluation_and_fails_closed():
    c, t, store = ask_app({DEFAULT_ANSWER_MODEL: [answered()]}, limit=3)
    shared = c.app.state.usage
    for _ in range(2):
        shared.reserve("evaluation")
    assert post(c, answer_model=DEFAULT_ANSWER_MODEL).status_code == 200  # last slot
    assert post(c, answer_model=DEFAULT_ANSWER_MODEL).status_code == 429
    store.fail = RuntimeError("firestore down")
    assert (
        post(c, answer_model=DEFAULT_ANSWER_MODEL).status_code == 500
    )  # never allowed through on a store failure


def test_owner_only_answer_model():
    c, _, _ = ask_app({})
    c.app.state.settings = Settings(frozenset({OWNER, "sa@p.iam.gserviceaccount.com"}))
    sa = {
        "X-Goog-Authenticated-User-Email": (
            "accounts.google.com:sa@p.iam.gserviceaccount.com"
        )
    }
    r = c.post(
        "/api/ask",
        headers=sa,
        json={
            "mode": "study",
            "form": "explanation",
            "question": "q",
            "answer_model": DEFAULT_ANSWER_MODEL,
        },
    )
    assert r.status_code == 403
