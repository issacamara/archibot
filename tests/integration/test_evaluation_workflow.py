"""Integrated evaluation workflow (issue #102; BR-017..BR-022, UX-021..UX-027).

The whole feature is driven the way production drives it: the owner API over HTTP starts
and controls runs, the queue's deliveries reach the private worker over HTTP, the real
engine, scoring, quota counters, run store and pin registry do the work, and only the
model transport is scripted (no network, no live model, no GCP). Every test runs on the
in-memory document store and, when the Firestore emulator is reachable, again on the
real Firestore stores in an isolated project. Assertions are on invariants (counts,
states, which stage ran how many times), never on timing.
"""

import pytest

from archivist import ingest
from archivist.engine import STAGE_PATH
from archivist.index_pins import PinRegistry
from archivist.models import ModelFailure
from archivist.preferences import DEFAULT_ANSWER_MODEL, DEFAULT_JUDGE_MODEL
from archivist.quota import QuotaExhausted
from tests.fakes import FakeStore
from tests.integration.harness import (
    OTHER,
    QUEUE_TOKEN,
    Stack,
    emulator_up,
    headers,
    inject,
)
from tests.runs.engine_env import ALL, ANSWER_OK, BANK, FB, Crash
from tests.runs.test_judging import V1, V2, make_index, verdict
from tests.test_model_catalog import PAID


@pytest.fixture(
    params=[
        "fake",
        pytest.param(
            "emulator",
            marks=pytest.mark.skipif(
                not emulator_up(), reason="Firestore emulator not running"
            ),
        ),
    ]
)
def backend(request):
    return request.param


@pytest.fixture
def stack(backend):
    return Stack(backend)


def attempts(stack, rid, qid, stage=None):
    out = stack.item(rid, qid).json()["attempts"]
    return [a for a in out if stage in (None, a["stage"])]


def provider_calls(stack):
    return stack.calls("answer"), stack.calls("judge")


def start_body(ids):
    return {
        "bank_version": BANK.bank_version,
        "question_ids": ids,
        "answer_model": DEFAULT_ANSWER_MODEL,
        "judge_model": DEFAULT_JUDGE_MODEL,
    }


def near_miss():
    dims = {
        n: {"score": 79.9999999}
        for n in ("correctness", "groundedness", "citation_accuracy", "completeness")
    }
    return verdict("study", dimensions=dims)


# -- BR-017, BR-019: start from the API, all 70 questions, answer -> judge -> report --
def test_all_70_questions_run_answer_judge_score_and_report(stack):
    rid = stack.begin()
    first = stack.detail(rid)["run"]
    assert first["state"] == "queued" and first["pending"] == 70
    assert len(stack.queue.stage_names()) == 1  # one task: one question in flight

    codes = stack.pump()
    assert set(codes) == {204} and len(codes) == 140

    detail = stack.detail(rid)
    run, report = detail["run"], detail["report"]
    assert run["state"] == "completed" and run["completed"] == 70
    assert [i["question_id"] for i in detail["items"]] == ALL
    assert report["overall"]["selected"] == 70
    assert report["overall"]["passes"] == 70 and report["overall"]["coverage"] == 1.0
    groups = report["by_category"]
    assert len(groups) == 7 and all(t["selected"] == 10 for t in groups.values())
    assert sorted(groups) == sorted({q.category for q in BANK.items})
    assert report["usage"]["attempts"] == 140 and report["errors"] == {}
    assert provider_calls(stack) == (70, 70)
    # exactly one answer and one judge attempt per question, judge by another model
    for item in detail["items"]:
        stages = [a["stage"] for a in attempts(stack, rid, item["question_id"])]
        assert stages == ["answer", "judge"]
    # isolation: the rubric reaches the judge only, never the answer request
    rubric = {q.id: q.rubric for q in BANK.items}
    answer_prompts = [p for kind, _, p in stack.transport.calls if kind == "answer"]
    judge_prompts = [p for kind, _, p in stack.transport.calls if kind == "judge"]
    assert len(answer_prompts) == len(judge_prompts) == 70
    assert not any(r in p for p in answer_prompts for r in rubric.values())
    for qid, text in zip(ALL, judge_prompts, strict=True):
        assert rubric[qid] in text
    # the shared counters saw exactly the 140 evaluation attempts
    assert stack.usage.read("2026-12-01")["evaluation"] == 140
    assert stack.usage.read("2026-12-01")["total"] == 140

    # at-least-once delivery: replaying every task repeats nothing and calls nothing
    for name in stack.queue.stage_names():
        stack.delivered.discard(name)
    assert set(stack.pump(limit=400)) == {204}
    assert provider_calls(stack) == (70, 70)
    assert stack.usage.read("2026-12-01")["total"] == 140


def test_evaluation_and_ask_share_the_200_call_allowance_150_for_evaluation(stack):
    rid = stack.begin()
    stack.pump()
    assert stack.state(rid) == "completed"
    assert stack.usage.read("2026-12-01") == {
        "total": 140, "interactive": 0, "evaluation": 140,
    }  # fmt: skip
    # a full run leaves 10 evaluation slots and 60 in total for Ask
    assert stack.ask_question().status_code == 200
    for _ in range(59):
        stack.app.state.usage.reserve("interactive")
    assert stack.usage.read("2026-12-01")["total"] == 200
    refused = stack.ask_question()
    assert refused.status_code == 429 and refused.json()["error"] == "daily_limit"
    assert int(refused.headers["Retry-After"]) >= 1
    with pytest.raises(QuotaExhausted):  # evaluation cannot take what Ask used
        stack.counters.reserve("evaluation")


def test_start_is_idempotent_and_one_run_is_active(stack):
    body = start_body(["Q01", "Q02"])
    key = {"Idempotency-Key": "same-key"}
    first = stack.api.post("/api/evaluations", headers=key, json=body)
    again = stack.api.post("/api/evaluations", headers=key, json=body)  # lost response
    assert first.status_code == again.status_code == 202
    assert first.json()["id"] == again.json()["id"]
    assert len(stack.api.get("/api/evaluations").json()["runs"]) == 1
    assert len(stack.queue.stage_names()) == 1  # replay dispatched nothing more
    changed = stack.api.post("/api/evaluations", headers=key, json=start_body(["Q01"]))
    assert changed.status_code == 409
    other = stack.start(["Q05"])  # a second active run is refused
    assert other.status_code == 409


# -- BR-017: settings, model selection and the free-only fallback --
def test_settings_choose_models_and_fallback_stays_free(stack):
    settings = stack.api.get("/api/settings")
    assert settings.status_code == 200
    body = settings.json()
    assert body["answer_model"] == DEFAULT_ANSWER_MODEL
    assert body["judge_model"] == DEFAULT_JUDGE_MODEL
    # a paid answer model needs a deliberate opt-in
    assert stack.start(["Q01"], answer_model=PAID).status_code == 422
    saved = stack.api.put(
        "/api/settings",
        headers={"If-Match": f'"{body["version"]}"'},
        json={
            "answer_model": PAID,
            "judge_model": DEFAULT_JUDGE_MODEL,
            "favorites": [],
            "free_fallbacks": [FB],
            "paid_opt_in": True,
            "question_ids": ["Q01", "Q02"],
        },
    )
    assert saved.status_code == 200, saved.text
    stack.transport.answer = [ModelFailure("server"), ANSWER_OK]
    rid = stack.begin(["Q01", "Q02"], answer_model=PAID)
    stack.pump()
    run = stack.detail(rid)
    assert run["run"]["configuration"]["answer_model"] == PAID
    assert run["run"]["state"] == "completed"
    # the paid model failed once; only the saved free fallback replaced it, never
    # another paid model, and the judge stayed a different model from the answerer
    models = [m for kind, m, _ in stack.transport.calls if kind == "answer"]
    assert set(models) <= {PAID, FB} and FB in models
    report = run["report"]
    assert report["fallback_events"]
    for qid in ("Q01", "Q02"):
        done = attempts(stack, rid, qid)
        answer_model = next(a for a in done if a["stage"] == "answer")["actual_model"]
        judge_model = next(a for a in done if a["stage"] == "judge")["actual_model"]
        assert answer_model != judge_model


def test_unavailable_or_identical_models_are_refused_at_start(stack):
    assert stack.start(["Q01"], answer_model="nobody/unknown:free").status_code == 422
    same = stack.start(["Q01"], judge_model=DEFAULT_ANSWER_MODEL)
    assert same.status_code == 422
    assert stack.api.get("/api/evaluations").json()["runs"] == []


# -- BR-019: quota wait and resume at UTC midnight --
def test_quota_exhaustion_waits_and_resumes_at_utc_midnight_without_repeats(stack):
    for _ in range(100):  # Ask-independent earlier evaluation use today
        stack.counters.reserve("evaluation")
    rid = stack.begin()
    stack.pump()
    waiting = stack.detail(rid)
    assert waiting["run"]["state"] == "waiting_for_quota_reset"
    assert waiting["run"]["resume_at"].startswith("2026-12-02T00:00")
    day1 = stack.usage.read("2026-12-01")
    assert day1["evaluation"] == 150  # never above 150
    done_before = waiting["run"]["completed"]
    calls_before = provider_calls(stack)
    assert sum(calls_before) == 50  # 100 of the 150 were spent before the run

    # the 50 slots reserved for Ask are still there while the run waits
    assert stack.ask_question().status_code == 200
    # an early wake is refused and costs nothing
    wake = next(n for n in stack.queue.stage_names() if n not in stack.delivered)
    assert stack.deliver(wake) == 503
    assert provider_calls(stack) == calls_before
    # pause/cancel remain possible while waiting; here the owner just waits

    stack.advance(hours=15)  # 2026-12-02 01:00 UTC, past reset plus margin
    codes = stack.pump(limit=400)
    assert 503 not in codes
    final = stack.detail(rid)
    assert final["run"]["state"] == "completed" and final["run"]["completed"] == 70
    assert done_before < 70
    # no stage repeated across the interruption: 140 provider calls for 140 stages
    assert provider_calls(stack) == (70, 70)
    for item in final["items"]:
        stages = [a["stage"] for a in attempts(stack, rid, item["question_id"])]
        assert stages == ["answer", "judge"]
    day2 = stack.usage.read("2026-12-02")
    assert day2["evaluation"] == 90 and day1["evaluation"] + day2["evaluation"] == 240


def test_a_judge_quota_stop_resumes_at_the_judge_stage(stack):
    for _ in range(149):
        stack.counters.reserve("evaluation")
    rid = stack.begin(["Q01", "Q02"])
    stack.pump()  # Q01 answer takes the last slot; its judge waits
    assert stack.state(rid) == "waiting_for_quota_reset"
    item = stack.item(rid, "Q01").json()
    assert item["stage"] == "judge" and len(attempts(stack, rid, "Q01")) == 1
    stack.advance(days=1)
    stack.pump()
    assert stack.state(rid) == "completed"
    assert (
        stack.calls("answer") == 2 and stack.calls("judge") == 2
    )  # no repeated answer


# -- BR-019: pause, resume, cancel, retry --
def test_pause_resume_cancel_and_retry_through_the_api(stack):
    rid = stack.begin(ALL[:6])
    stack.pump(limit=5)
    assert stack.action(rid, "pause").status_code == 202
    made = provider_calls(stack)
    stack.pump()  # the queued task is acknowledged without a call while paused
    assert stack.state(rid) == "paused" and provider_calls(stack) == made
    assert stack.action(rid, "resume").status_code == 202
    stack.pump(limit=2)
    key = "cancel-1"
    assert stack.action(rid, "cancel", key=key).status_code == 202
    replay = stack.action(rid, "cancel", key=key)  # same key: no second effect
    assert replay.status_code == 202
    spent = provider_calls(stack)
    stack.pump()
    assert provider_calls(stack) == spent  # nothing new after the cancel
    view = stack.detail(rid)
    assert view["run"]["state"] == "cancelled"
    kinds = {i["status"] for i in view["items"]}
    assert "unprocessed" in kinds and "complete" in kinds  # completed work is kept
    assert stack.action(rid, "resume").status_code == 409  # cancelled is permanent
    assert stack.action(rid, "retry").status_code == 409
    # the slot is free again
    assert stack.start(["Q01"]).status_code == 202


def test_stage_retry_repeats_only_the_failed_stage(stack):
    fault = inject(stack, "Q03", "judge", ModelFailure("server"), times=10)
    rid = stack.begin(ALL[:5])
    stack.pump()
    view = stack.detail(rid)
    assert view["run"]["state"] == "completed_with_errors"
    pending = [i for i in view["items"] if i["status"] != "complete"]
    assert [i["question_id"] for i in pending] == ["Q03"]
    before = {q: len(attempts(stack, rid, q)) for q in ALL[:5]}
    answers, judges = provider_calls(stack)
    # the owner fixes the cause; retry re-queues the judge of Q03 alone
    fault.stop()
    assert stack.action(rid, "retry").status_code == 202
    stack.pump()
    assert stack.state(rid) == "completed"
    assert stack.calls("answer") == answers  # no answer was repeated
    assert stack.calls("judge") == judges + 1
    after = {q: len(attempts(stack, rid, q)) for q in ALL[:5]}
    assert all(after[q] == before[q] for q in ALL[:5] if q != "Q03")
    assert after["Q03"] == before["Q03"] + 1
    # the original answer is preserved for the pending judge
    kept = [a for a in attempts(stack, rid, "Q03") if a["stage"] == "answer"]
    assert len(kept) == 1 and kept[0]["text"]


# -- BR-022: crash recovery and replay --
def test_crash_after_a_call_started_is_flagged_uncertain_and_never_repeated(stack):
    inject(stack, "Q02", "judge", Crash())
    rid = stack.begin(["Q01", "Q02", "Q03"])
    codes = stack.pump()
    assert codes[-1] == 500  # the worker died mid-call: the lease is still held
    assert stack.state(rid) == "running"
    # Cloud Tasks retries the delivery while the lease lives: told to come back
    name = next(n for n in stack.queue.stage_names() if n not in stack.delivered)
    assert stack.deliver(name) == 503
    judges = stack.calls("judge")
    stack.advance(minutes=11)  # past the 600 s lease
    assert stack.reconcile() == 204  # recovery flags the attempt; it does not repeat it
    assert stack.calls("judge") == judges
    stack.pump()
    view = stack.detail(rid)
    assert view["run"]["state"] == "completed_with_errors"
    parked = stack.item(rid, "Q02").json()
    assert parked["error_kind"] == "uncertain_attempt"
    assert stack.item(rid, "Q03").json()["status"] == "complete"  # later items ran
    # explicit retry repeats the judge of Q02 only
    answers = stack.calls("answer")
    assert stack.action(rid, "retry").status_code == 202
    stack.pump()
    assert stack.state(rid) == "completed"
    assert stack.calls("answer") == answers


def test_crash_before_any_call_is_redispatched_not_flagged(stack, monkeypatch):
    real = stack.counters.reserve
    boom = [True]

    def reserve(scope):
        if boom[0]:
            boom[0] = False
            raise Crash()  # dies before the provider is reached
        return real(scope)

    monkeypatch.setattr(stack.counters, "reserve", reserve)
    rid = stack.begin(["Q01"])
    assert stack.pump()[-1] == 500
    stack.advance(minutes=11)
    stack.reconcile()
    stack.pump()
    assert stack.state(rid) == "completed"
    assert stack.item(rid, "Q01").json()["error_kind"] is None
    assert provider_calls(stack) == (1, 1)


def test_a_failed_send_leaves_the_run_queued_and_reconciliation_dispatches_it(stack):
    stack.queue.fail = True
    rid = stack.begin(["Q01"])  # queue down: the start still succeeds
    assert stack.state(rid) == "queued" and stack.queue.stage_names() == []
    stack.queue.fail = False
    assert stack.reconcile() == 204
    stack.pump()
    assert stack.state(rid) == "completed"


# -- BR-020, UX-024: pinned index protection, deletion and purge --
def test_a_pinned_index_survives_cleanup_and_rotation_until_the_run_is_deleted(stack):
    objects = {
        **make_index(V1, ["alpha passage", "beta passage"]),
        **make_index(V2, ["gamma passage", "delta passage"]),
    }
    stack.objects.objects.update(objects)
    corpus = FakeStore(dict(objects))
    pins = PinRegistry(stack.docs)
    rid = stack.begin(["Q01", "Q02"])
    stack.pump(limit=1)  # the answer of Q01 is saved against V1
    stack.current = V2  # a new index is published
    removed = ingest.prune(corpus, keep=1, pins=pins)
    assert V1 not in {v for v in removed}  # the pinned version is kept
    assert any(k.startswith(f"index/{V1}/") for k in corpus.objects)
    stack.pump()  # judging reconstructs its evidence from the retained V1
    assert stack.state(rid) == "completed"
    assert stack.detail(rid)["run"]["index_version"] == V1
    # the judge saw the passages of the pinned V1, not those of the new current index
    judged = next(p for kind, _, p in stack.transport.calls if kind == "judge")
    assert "alpha passage" in judged and "gamma passage" not in judged
    assert stack.api.delete(f"/api/evaluations/{rid}").status_code in (200, 204)
    ingest.prune(corpus, keep=1, pins=pins)
    assert not any(k.startswith(f"index/{V1}/") for k in corpus.objects)  # released
    assert any(k.startswith(f"index/{V2}/") for k in corpus.objects)


def test_delete_is_confirmed_state_only_hides_and_purges_everything(stack):
    rid = stack.begin(["Q01", "Q02"])
    assert stack.api.delete(f"/api/evaluations/{rid}").status_code == 409  # active
    stack.pump(limit=1)
    stack.action(rid, "cancel")
    assert len(stack.docs.find("evaluation_items", "run_id", rid)) == 2
    assert stack.api.delete(f"/api/evaluations/{rid}").status_code == 204
    assert stack.api.get(f"/api/evaluations/{rid}").status_code == 404
    assert stack.api.get("/api/evaluations").json()["runs"] == []
    stack.reconcile()  # finishes the asynchronous purge, if any is left
    assert stack.docs.find("evaluation_items", "run_id", rid) == []  # children gone
    (kept,) = stack.docs.find("evaluation_runs", "id", rid)
    assert kept["tombstoned"] is True  # the tombstone stays to refuse stale writers
    replay = stack.api.post(  # the deleted run's start key no longer finds it
        "/api/evaluations",
        headers={"Idempotency-Key": "key-1"},
        json=start_body(["Q01", "Q02"]),
    )
    assert replay.status_code == 404
    # a late task for the deleted run is acknowledged and calls no model
    calls = provider_calls(stack)
    stack.pump()
    assert provider_calls(stack) == calls
    assert stack.start(["Q01"]).status_code == 202  # the slot is free


# -- BR-020, UX-024: owner-only access and cross-owner denial --
def test_owner_only_access_and_cross_owner_denial(backend):
    stack = Stack(backend)
    rid = stack.begin(["Q01", "Q02"])
    stack.pump()
    intruder = stack.client_for(OTHER)  # another signed-in owner on the same stores
    assert intruder.get(f"/api/evaluations/{rid}").status_code == 404
    assert intruder.get(f"/api/evaluations/{rid}/items/Q01").status_code == 404
    assert intruder.get("/api/evaluations").json()["runs"] == []
    review = intruder.patch(
        f"/api/evaluations/{rid}/items/Q01/review",
        headers={"If-Match": '"0"'},
        json={"verdict": "fail"},
    )
    assert review.status_code == 404
    assert intruder.delete(f"/api/evaluations/{rid}").status_code == 404
    assert (
        intruder.post(
            f"/api/evaluations/{rid}/actions",
            headers={"Idempotency-Key": "x"},
            json={"action": "cancel"},
        ).status_code
        == 404
    )
    assert stack.item(rid, "Q01").json()["review"]["verdict"] is None  # untouched
    # the intruder has its own empty history and may run its own evaluation
    assert intruder.get("/api/evaluations").json()["runs"] == []
    # anonymous and service-account callers are refused outright
    anon = stack.api.__class__(stack.app, raise_server_exceptions=False)
    for path in ("/api/evaluations", f"/api/evaluations/{rid}"):
        assert anon.get(path).status_code == 403
    sa = stack.api.get(
        "/api/evaluations", headers=headers("sa@proj.iam.gserviceaccount.com")
    )
    assert sa.status_code == 403


def test_only_the_queue_identity_reaches_the_worker_and_nothing_runs_otherwise(stack):
    rid = stack.begin(["Q01"])
    task = next(iter(stack.queue.tasks.values()))["payload"]
    for hdrs, code in (({}, 401), ({"authorization": "Bearer other"}, 403)):
        assert (
            stack.worker.post(STAGE_PATH, json=task, headers=hdrs).status_code == code
        )
    assert stack.worker.post("/internal/evaluation-reconcile").status_code == 401
    assert (
        stack.worker.post(STAGE_PATH, json={"x": 1}, headers=QUEUE_TOKEN).status_code
        == 422
    )
    assert provider_calls(stack) == (
        0,
        0,
    )  # an unauthenticated caller never ran a stage
    assert stack.state(rid) == "queued"


# -- BR-018, UX-022: review, override and ETag conflicts --
def test_review_override_etag_conflicts_and_the_near_miss(stack):
    stack.transport.judge = [verdict("study"), near_miss()]
    rid = stack.begin(["Q01", "Q02"])
    stack.pump()
    patch = f"/api/evaluations/{rid}/items/Q01/review"
    first = stack.item(rid, "Q01")
    assert first.headers["etag"] == '"0"'
    # no verdict: the automated outcome stands; a stale or missing ETag never writes
    assert stack.api.patch(patch, json={"note": "x"}).status_code == 422
    won = stack.api.patch(patch, headers={"If-Match": '"0"'}, json={"verdict": "fail"})
    assert won.status_code == 200 and won.json()["final_verdict"] == "fail"
    assert won.json()["automated"] == "pass"  # the machine result stays visible
    lost = stack.api.patch(patch, headers={"If-Match": '"0"'}, json={"note": "mine"})
    assert lost.status_code == 412
    now = stack.item(rid, "Q01").json()["review"]
    assert now["verdict"] == "fail" and now["note"] == ""  # the loser wrote nothing
    # reapply against the fresh version: the note lands, the verdict is untouched
    ok = stack.api.patch(
        patch, headers={"If-Match": f'"{now["version"]}"'}, json={"note": "mine"}
    )
    assert ok.status_code == 200 and ok.json()["verdict"] == "fail"
    # clearing the override restores the machine precedence
    cleared = stack.api.patch(
        patch, headers={"If-Match": f'"{ok.json()["version"]}"'}, json={"verdict": None}
    )
    assert cleared.status_code == 200 and cleared.json()["final_verdict"] == "pass"
    # report: the near miss displays 80.0 but fails on the exact 79.9999999
    q2 = next(i for i in stack.detail(rid)["items"] if i["question_id"] == "Q02")
    auto = stack.item(rid, "Q02").json()["automated"]
    assert q2["score"] == 79.9999999 and auto["display_score"] == 80.0
    assert q2["automated"] == "fail" and q2["final_verdict"] == "fail"
    assert "Overall score below 80" in auto["reasons"]
    overall = stack.detail(rid)["report"]["overall"]
    assert (overall["passes"], overall["fails"]) == (1, 1)
    # attempts and the original assessment are kept when an override changes
    assert [a["stage"] for a in attempts(stack, rid, "Q01")] == ["answer", "judge"]


def test_override_changes_the_report_and_agreement(stack):
    stack.transport.judge = [verdict("study"), near_miss()]
    rid = stack.begin(["Q01", "Q02"])
    stack.pump()
    assert stack.detail(rid)["report"]["agreement_rate"] is None  # no owner verdict yet
    for qid, mine in (("Q01", "pass"), ("Q02", "pass")):
        version = stack.item(rid, qid).json()["review"]["version"]
        r = stack.api.patch(
            f"/api/evaluations/{rid}/items/{qid}/review",
            headers={"If-Match": f'"{version}"'},
            json={"verdict": mine},
        )
        assert r.status_code == 200
    report = stack.detail(rid)["report"]
    assert report["overall"]["passes"] == 2  # overrides take precedence
    assert report["agreement_compared"] == 2 and report["agreement_rate"] == 0.5
    assert report["usage"]["attempts"] == 4  # an override never costs a model call


def test_review_is_allowed_while_a_judgment_is_pending(stack):
    inject(stack, "Q02", "judge", ModelFailure("server"), times=10)
    rid = stack.begin(["Q01", "Q02"])
    stack.pump()
    item = stack.item(rid, "Q02")
    assert item.json()["status"] != "complete"  # manual review stands in for the judge
    r = stack.api.patch(
        f"/api/evaluations/{rid}/items/Q02/review",
        headers={"If-Match": item.headers["etag"]},
        json={"verdict": "pass", "note": "judged by hand"},
    )
    assert r.status_code == 200 and r.json()["final_verdict"] == "pass"
