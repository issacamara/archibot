"""Durable run processing (issue #96): AC-1 lifecycle and AC-2 replay, crash and quota.

Fixtures only: scripted provider, in-memory store and queue, injected clock."""

from datetime import UTC, datetime, timedelta

import pytest

from archibot import runs
from archibot.engine import RECONCILE_PATH, STAGE_PATH
from archibot.models import ModelFailure
from tests.runs.engine_env import ANSWER_OK, FB, OWNER, Crash, Env


def started(**kw):
    env = Env(**kw)
    env.start_dispatch()
    return env


# AC-1: stage leases, dispatch, one active run ------------------------------


def test_run_completes_one_stage_at_a_time_with_deterministic_tasks():
    env = started()
    assert env.drain() == ["ack"] * 6
    run = env.view()
    assert (run["state"], run["completed"], run["pending"]) == ("completed", 3, 0)
    assert env.queue.stage_names() == [f"eval-{env.rid}-{i}" for i in range(1, 7)]
    stages = [
        (t["payload"]["item_id"], t["payload"]["stage"])
        for t in map(env.queue.tasks.get, env.queue.stage_names())
    ]
    assert stages == [
        (q, s) for q in ("Q01", "Q02", "Q03") for s in ("answer", "judge")
    ]
    assert env.kinds("Q02") == [("answer", None), ("judge", None)]
    assert env.transport.count("answer") == env.transport.count("judge") == 3
    assert env.usage.days and next(iter(env.usage.days.values()))["evaluation"] == 6


def test_public_run_hides_worker_bookkeeping():
    env = started()
    assert (
        not {"intent", "lease", "dispatched", "dispatch_revision", "rate_waits"}
        & env.view().keys()
    )
    assert env.raw()["intent"]["revision"] == 1


def test_answer_evidence_is_saved_and_the_rubric_never_reaches_the_answer_request():
    env = started(ids=("Q01",))
    env.drain()
    ans = env.item()["attempts"][0]
    assert ans["retrieved"] == [
        {"passage_id": "c1", "score": 1.0},
        {"passage_id": "c2", "score": 1.0},
    ]
    assert ans["citations"] == ["c1"] and ans["response_type"] == "answer"
    assert ans["index_version"] == env.run["index_version"]
    assert (ans["requested_model"], ans["actual_model"]) == (
        env.run["configuration"]["answer_model"],
        env.run["configuration"]["answer_model"],
    )
    rubric = env.item()["question"]["rubric"]
    answer_prompts = [p for k, _, p in env.transport.calls if k == "answer"]
    assert rubric not in answer_prompts[0]


def test_only_one_run_is_active_and_a_slot_is_reacquired_only_for_retry():
    env = started(ids=("Q01",))
    with pytest.raises(runs.ActiveRunExists):
        env.other("k2", ("Q02",))
    env.drain()
    assert env.view()["state"] == "completed"
    other = env.other("k2", ("Q02",))
    assert other["state"] == "queued"
    with pytest.raises(runs.StateConflict):
        env.engine.retry(env.rid)  # a completed run has nothing to retry


def test_lifecycle_table_is_enforced():
    env = started()
    env.drain()  # completed
    for state in ("running", "queued", "paused", "cancelled"):
        with pytest.raises(runs.StateConflict):
            env.svc.set_state(OWNER, env.rid, state)
    env2 = Env()
    env2.svc.set_state(OWNER, env2.rid, "cancelled")
    for state in ("queued", "running", "paused", "completed"):
        with pytest.raises(runs.StateConflict):
            env2.svc.set_state(OWNER, env2.rid, state)
    env2.svc.set_state(OWNER, env2.rid, "cancelled")  # idempotent
    env3 = Env()
    env3.svc.set_state(OWNER, env3.rid, "paused")
    with pytest.raises(runs.StateConflict):
        env3.svc.set_state(OWNER, env3.rid, "waiting_for_quota_reset")


def test_a_stage_in_flight_is_not_started_twice():
    env = started(ids=("Q01",))
    seen = []

    def during_call(kind, model):
        seen.append(env.engine.handle_stage(env.rid, "Q01", "answer", 1))

    env.transport.hook = during_call
    env.drain()
    assert seen[0] == "retry"  # leased: the duplicate is retried later, no second call
    assert env.transport.count("answer") == 1


# AC-2: replay ------------------------------


def test_replaying_every_task_repeats_no_completed_work():
    env = started()
    env.drain()
    calls, usage = len(env.transport.calls), dict(next(iter(env.usage.days.values())))
    before = [env.item(q) for q in ("Q01", "Q02", "Q03")]
    for name in env.queue.stage_names():
        assert env.deliver(name) == "ack"
    assert len(env.transport.calls) == calls
    assert next(iter(env.usage.days.values())) == usage
    assert [env.item(q) for q in ("Q01", "Q02", "Q03")] == before


def test_a_failed_send_after_the_checkpoint_is_recovered_by_reconciliation():
    env = started(ids=("Q01",))
    env.queue.fail = True  # the next intent is saved but cannot be sent
    env.deliver(env.queue.stage_names()[0])
    raw = env.raw()
    assert raw["intent"]["stage"] == "judge" and raw["dispatched"] == 1
    assert env.item()["stage"] == "judge"
    env.queue.fail = False
    stats = env.engine.reconcile()
    assert stats["dispatched"] == 1
    env.drain()
    assert env.view()["state"] == "completed"
    assert env.transport.count("answer") == 1


def test_a_stale_delivery_resends_an_unsent_intent():
    env = started(ids=("Q01",))
    env.queue.fail = True
    first = env.queue.stage_names()[0]
    env.deliver(first)
    env.queue.fail = False
    assert env.deliver(first) == "ack"  # duplicate of a finished task
    assert len(env.queue.stage_names()) == 2  # and it sent the judge task


def test_crash_after_a_provider_call_started_is_flagged_not_repeated():
    env = started()
    env.transport.answer = [Crash(), ANSWER_OK]
    with pytest.raises(Crash):
        env.deliver(env.queue.stage_names()[0])
    assert env.raw()["lease"]["call_started"] is True
    assert env.deliver(env.queue.stage_names()[0]) == "retry"  # still leased
    env.advance(minutes=11)  # the lease expires
    stats = env.engine.reconcile()
    assert stats["recovered"] == 1
    assert env.kinds("Q01") == [("answer", "uncertain_attempt")]
    assert env.item("Q01")["parked"] is True
    env.drain()  # later items carry on
    run = env.view()
    assert (run["state"], run["completed"]) == ("completed_with_errors", 2)
    calls_before = env.transport.count("answer")
    # explicit retry repeats only the flagged stage
    env.engine.retry(env.rid, ["Q01"])
    env.drain()
    assert env.view()["state"] == "completed"
    assert env.transport.count("answer") == calls_before + 1
    assert env.transport.count("judge") == 3
    assert env.kinds("Q01") == [
        ("answer", "uncertain_attempt"),
        ("answer", None),
        ("judge", None),
    ]


def test_crash_before_any_provider_call_is_simply_redispatched():
    env = started(ids=("Q01",))
    good = env.stages._snapshot

    def die():
        raise Crash

    env.stages._snapshot = die  # the process dies before a call or a counter slot
    with pytest.raises(Crash):
        env.deliver(env.queue.stage_names()[0])
    assert env.raw()["lease"]["call_started"] is False
    env.stages._snapshot = good
    env.advance(minutes=11)
    assert env.engine.reconcile()["recovered"] == 1
    assert env.kinds() == []  # nothing is flagged: no call can have been made
    assert len(env.queue.stage_names()) == 2  # the same stage, a new revision
    env.drain()
    assert env.view()["state"] == "completed"
    assert env.transport.count("answer") == 1


def test_infrastructure_error_before_a_call_releases_the_lease_and_retries():
    env = started(ids=("Q01",))
    good = env.stages._snapshot
    env.stages._snapshot = lambda: (_ for _ in ()).throw(OSError("catalog down"))
    assert env.deliver(env.queue.stage_names()[0]) == "retry"
    assert env.raw()["lease"] is None
    env.stages._snapshot = good
    env.drain()
    assert env.view()["state"] == "completed"


# AC-1/AC-2: quota recovery in both stages ------------------------------


@pytest.mark.parametrize(
    ("limit", "stage", "item"), [(2, "answer", "Q02"), (3, "judge", "Q02")]
)
def test_quota_exhaustion_saves_progress_and_resumes_the_same_stage(limit, stage, item):
    env = started(limit=limit)
    env.drain()
    run = env.view()
    reset = datetime(2026, 12, 2, tzinfo=UTC)
    assert run["state"] == "waiting_for_quota_reset"
    assert run["resume_at"].startswith("2026-12-02T00:00:05")
    task = env.queue.tasks[env.queue.stage_names()[-1]]
    assert task["at"] == reset + timedelta(seconds=5)
    assert (task["payload"]["item_id"], task["payload"]["stage"]) == (item, stage)
    assert env.item("Q01")["stage"] == "complete"  # progress kept
    done_calls = len(env.transport.calls)
    assert env.drain() == []  # nothing is due before the reset
    env.engine.resume(env.rid)  # explicit resume of a wait changes nothing
    assert env.view()["state"] == "waiting_for_quota_reset"
    # an early delivery is asked to retry, with no call
    assert env.deliver(env.queue.stage_names()[-1]) == "retry"
    assert len(env.transport.calls) == done_calls
    for _ in range(4):  # the allowance is this small every day: wait again as needed
        if env.view()["state"] == "completed":
            break
        env.t = datetime.fromisoformat(env.view()["resume_at"]) + timedelta(minutes=1)
        env.drain()
    run = env.view()
    assert run["state"] == "completed" and run["resume_at"] is None
    # nothing completed was repeated: one answer and one judge per item
    assert env.transport.count("answer") == env.transport.count("judge") == 3


def test_provider_quota_backs_off_boundedly_and_resets_after_success():
    env = started(ids=("Q01", "Q02"))
    env.transport.answer = [ModelFailure("quota")] * 3 + [ANSWER_OK]
    waits = []
    for _ in range(3):
        env.drain()
        assert env.view()["state"] == "waiting_for_quota_reset"
        resume = datetime.fromisoformat(env.view()["resume_at"])
        waits.append(resume - env.t)
        env.t = resume + timedelta(seconds=1)
    assert waits == [timedelta(minutes=m) for m in (15, 30, 60)]
    env.drain()
    assert env.view()["state"] == "completed"
    assert env.raw()["quota_waits"] == 0


def test_provider_backoff_is_capped():
    env = started(ids=("Q01",))
    env.transport.answer = [ModelFailure("quota")]
    waits = []
    for _ in range(6):
        env.drain()
        waits.append(datetime.fromisoformat(env.view()["resume_at"]) - env.t)
        env.t = datetime.fromisoformat(env.view()["resume_at"]) + timedelta(seconds=1)
    assert max(waits) == timedelta(hours=6) and waits[0] == timedelta(minutes=15)


# short rate limits: wait and repeat the stage, a bounded number of times ----

RATE = ModelFailure("rate")


def wake(env):
    """Advance to the scheduled wake; returns how long the run waited."""
    at = env.queue.tasks[env.queue.stage_names()[-1]]["at"]
    waited, env.t = at - env.t, at
    return waited


@pytest.mark.parametrize("stage", ["answer", "judge"])
def test_rate_limited_stage_waits_and_is_repeated_not_parked(stage):
    env = started(ids=("Q01", "Q02"))
    ok = ANSWER_OK if stage == "answer" else None
    setattr(env.transport, stage, [RATE, RATE, ok])  # both models, then recovery
    env.drain()
    assert env.view()["state"] == "waiting_for_quota_reset"
    assert wake(env) == timedelta(minutes=1)
    env.drain()
    assert env.view()["state"] == "completed"
    assert env.kinds("Q01") == [("answer", None), ("judge", None)]
    assert env.transport.count("answer" if stage == "judge" else "judge") == 2
    assert env.raw()["rate_waits"] == {}


def test_a_lasting_rate_limit_parks_after_bounded_waits_and_retry_waits_again():
    env = started(ids=("Q01", "Q02"))
    env.transport.judge = [RATE]
    env.drain()
    waits = []
    while env.view()["state"] == "waiting_for_quota_reset":
        waits.append(wake(env))
        env.drain()
    assert waits == [timedelta(minutes=m) for m in (1, 2, 4, 8)]
    assert env.view()["state"] == "completed_with_errors"
    # the wait budget is per outage: Q02 is tried once, not hammered
    for q in ("Q01", "Q02"):
        assert env.kinds(q) == [("answer", None), ("judge", "judge_failed")]
    assert env.transport.count("judge") == (5 + 1) * 2
    env.engine.retry(env.rid)
    env.drain()
    assert env.view()["state"] == "waiting_for_quota_reset"
    assert wake(env) == timedelta(minutes=1)


@pytest.mark.parametrize(
    ("retry_after", "wait"),
    [
        (300, timedelta(minutes=5)),
        (5, timedelta(minutes=1)),
        (10**9, timedelta(hours=6)),
    ],
)
def test_retry_after_lengthens_the_wait_within_the_cap(retry_after, wait):
    env = started(ids=("Q01",))
    env.transport.judge = [RATE, ModelFailure("rate", retry_after)]
    env.drain()
    assert wake(env) == wait


def test_a_wake_is_never_scheduled_before_its_not_before():
    # Cloud Tasks gets whole seconds: an early delivery would cost a 660 s queue retry
    env = started(ids=("Q01",))
    env.t += timedelta(microseconds=900_000)
    env.transport.judge = [RATE]
    env.drain()
    at = env.queue.tasks[env.queue.stage_names()[-1]]["at"]
    assert at.microsecond == 0 and at - env.t >= timedelta(minutes=1)


def test_a_run_saved_before_rate_waits_existed_still_waits():
    env = started(ids=("Q01",))

    def drop(tx):
        run = tx.get(runs.RUNS, env.rid)
        run.pop("rate_waits")
        tx.set(runs.RUNS, env.rid, run)

    env.docs.transact(drop)
    env.transport.answer = [RATE]
    env.drain()
    assert wake(env) == timedelta(minutes=1)


# AC-1: pause, resume, cancel ------------------------------


def test_pause_keeps_the_next_stage_until_an_explicit_resume():
    env = started()
    env.deliver(env.queue.stage_names()[0])  # Q01 answer
    env.engine.pause(env.rid)
    assert env.view()["state"] == "paused"
    assert env.drain() == ["ack"]  # the judge task is acknowledged without a call
    assert env.transport.count("judge") == 0
    assert env.raw()["intent"]["stage"] == "judge"
    env.advance(hours=3)
    assert env.engine.reconcile()["dispatched"] == 0  # paused runs are not woken
    assert env.drain() == []
    env.engine.resume(env.rid)
    env.drain()
    assert env.view()["state"] == "completed"
    assert env.transport.count("answer") == 3


def test_pause_during_a_call_keeps_the_result_and_stops_there():
    env = started(ids=("Q01", "Q02"))
    env.transport.hook = lambda kind, model: env.engine.pause(env.rid)
    env.drain()
    assert env.kinds("Q01") == [("answer", None)]  # in-flight result accepted
    assert env.view()["state"] == "paused" and env.raw()["lease"] is None
    assert env.transport.count("answer") == 1
    env.transport.hook = None
    env.engine.resume(env.rid)
    env.drain()
    assert env.view()["state"] == "completed"


def test_pause_between_fallback_attempts_makes_no_further_call():
    env = started(ids=("Q01",))
    env.transport.answer = [ModelFailure("server"), ANSWER_OK]
    env.transport.hook = lambda kind, model: env.engine.pause(env.rid)
    env.drain()
    assert env.transport.count("answer") == 1  # the fallback never started
    assert env.kinds() == [] and env.raw()["lease"] is None
    env.transport.hook = None
    env.engine.resume(env.rid)
    env.drain()
    assert env.view()["state"] == "completed"
    assert env.transport.calls[1][1] == FB or env.item()["attempts"][0]["actual_model"]


def test_cancel_stops_new_calls_and_keeps_the_outstanding_result_once():
    env = started()
    env.transport.hook = lambda kind, model: env.engine.cancel(env.rid)
    env.drain()
    run = env.view()
    assert run["state"] == "cancelled"
    assert env.kinds("Q01") == [("answer", None)]
    assert env.item("Q01")["unprocessed"] is True  # its judge stage never ran
    assert env.item("Q02")["unprocessed"] and env.item("Q03")["unprocessed"]
    assert env.transport.count("answer") == 1 and env.transport.count("judge") == 0
    assert env.raw()["lease"] is None
    # the slot frees once the outstanding request settled
    other = env.other("k2", ("Q05",))
    assert other["state"] == "queued"


def test_a_cancelled_run_never_resumes():
    env = started()
    env.engine.cancel(env.rid)
    for act in (env.engine.resume, env.engine.retry):
        with pytest.raises(runs.StateConflict):
            act(env.rid)
    with pytest.raises(runs.StateConflict):
        env.svc.set_state(OWNER, env.rid, "running")
    assert env.drain() == ["ack"]  # the already-queued task is acknowledged, no call
    env.engine.cancel(env.rid)  # idempotent
    env.advance(days=2)
    env.engine.reconcile()
    assert env.transport.calls == [] and env.view()["state"] == "cancelled"
    assert env.queue.reconcile_names()


def test_cancel_while_waiting_for_quota_ends_the_wait():
    env = started(limit=2)
    env.drain()
    assert env.view()["state"] == "waiting_for_quota_reset"
    env.engine.cancel(env.rid)
    env.t = datetime(2026, 12, 2, 1, tzinfo=UTC)
    assert env.drain() == ["ack"]
    assert env.view()["state"] == "cancelled" and env.transport.count("answer") == 1


def test_cancel_after_the_judge_quota_wait_marks_remaining_unprocessed():
    env = started(limit=3)
    env.drain()  # waits at Q02 judge
    env.engine.cancel(env.rid)
    assert env.item("Q02")["unprocessed"] and env.item("Q03")["unprocessed"]
    assert env.item("Q01")["stage"] == "complete" and not env.item("Q01").get(
        "unprocessed"
    )


def test_a_deleted_run_acknowledges_late_tasks():
    env = started(ids=("Q01",))
    env.engine.cancel(env.rid)
    env.svc.delete(OWNER, env.rid)
    assert env.deliver(env.queue.stage_names()[0]) == "ack"
    assert env.transport.calls == []


# AC-2: pending outcomes, retry ------------------------------


def test_no_independent_judge_leaves_the_item_pending_and_later_items_run():
    env = started(
        cfg={"judge_model": "nvidia/nemotron-3.5-super-vl:free", "free_fallbacks": []}
    )
    env.drain()
    run = env.view()
    assert run["state"] == "completed_with_errors" and run["completed"] == 0
    for q in ("Q01", "Q02", "Q03"):
        assert env.kinds(q)[-1] == ("judge", "no_independent_judge")
        assert env.item(q)["parked"] is True
    assert env.transport.count("answer") == 3 and env.transport.count("judge") == 0
    assert env.view()["id"] == env.rid


def test_judge_failed_then_judge_only_retry():
    env = started(ids=("Q01", "Q02"), cfg={"free_fallbacks": []})
    env.transport.judge = ["not json", None]
    env.drain()
    assert env.kinds("Q01")[-1] == ("judge", "judge_failed")
    assert env.item("Q02")["stage"] == "complete"
    assert env.view()["state"] == "completed_with_errors"
    answers = env.transport.count("answer")
    env.engine.retry(env.rid)
    env.drain()
    assert env.view()["state"] == "completed"
    assert env.transport.count("answer") == answers  # judge only
    assert env.transport.count("judge") == 3


@pytest.mark.parametrize("kind", ["missing_index", "missing_passage"])
def test_missing_evidence_is_pending_not_scored(kind):
    env = started(ids=("Q01", "Q02"))
    env.deliver(env.queue.stage_names()[0])  # Q01 answered against the pinned index
    if kind == "missing_index":
        env.objects.objects.clear()
    else:  # the saved retrieval refers to a passage the pinned index lacks
        key = ("evaluation_items", f"{env.rid}:Q01")
        env.docs.docs[key]["attempts"][0]["retrieved"].append(
            {"passage_id": "c9", "score": 0.5}
        )
    env.drain()
    assert env.kinds("Q01")[-1] == ("judge", kind)
    assert env.item("Q01")["parked"] is True
    assert env.transport.count("judge") == (
        0 if kind == "missing_index" else 1
    )  # Q02 only


def test_retry_only_accepts_failed_or_pending_stages():
    env = started(ids=("Q01", "Q02"), cfg={"free_fallbacks": []})
    env.transport.judge = ["bad", None]
    env.drain()
    with pytest.raises(runs.StateConflict):
        env.engine.retry(env.rid, ["Q02"])  # Q02 succeeded
    with pytest.raises(runs.InvalidInput):
        env.engine.retry(env.rid, ["Q99"])
    with pytest.raises(runs.InvalidInput):
        env.engine.retry(env.rid, ["Q01", "Q01"])
    env.engine.retry(env.rid, ["Q01"])
    assert env.view()["state"] == "queued"  # completed_with_errors reacquired the slot
    other = None
    with pytest.raises(runs.ActiveRunExists):
        other = env.other("k2", ("Q05",))
    assert other is None


def test_retry_needs_a_free_slot():
    env = started(ids=("Q01",), cfg={"free_fallbacks": []})
    env.transport.judge = ["bad"]
    env.drain()
    assert env.view()["state"] == "completed_with_errors"
    other = env.other("k2", ("Q02",))
    with pytest.raises(runs.ActiveRunExists):
        env.engine.retry(env.rid)
    assert other["state"] == "queued"
    assert env.item("Q01")["parked"] is True  # nothing changed


def test_answer_failures_are_recorded_separately_and_retried():
    env = started(ids=("Q01", "Q02"))
    env.transport.answer = [ModelFailure("server"), ModelFailure("server"), ANSWER_OK]
    env.drain()
    assert env.kinds("Q01") == [("answer", "generation_failed")]
    assert env.item("Q02")["stage"] == "complete"
    env.engine.retry(env.rid, ["Q01"])
    env.drain()
    assert env.view()["state"] == "completed"


# reconciliation ------------------------------


def test_reconcile_schedules_its_successor_first_and_writes_a_heartbeat():
    env = started()
    env.queue.fail = True
    env.engine._scheduled_slot = 0
    with pytest.raises(OSError):
        env.engine.reconcile()  # no successor, so no work and no heartbeat
    assert ("evaluation_worker", "heartbeat") not in env.docs.docs
    env.queue.fail = False
    env.engine.reconcile()
    (name,) = env.queue.reconcile_names()
    assert name == f"eval-reconcile-{int(env.t.timestamp() // 300) + 1}"
    assert env.queue.tasks[name]["path"] == RECONCILE_PATH
    beat = env.docs.docs[("evaluation_worker", "heartbeat")]
    assert beat["at"].startswith("2026-12-01T10:00:00")


def test_a_lost_task_is_replaced_under_a_new_revision():
    env = started(ids=("Q01",))
    old = env.queue.stage_names()[0]
    env.advance(minutes=30)
    assert env.engine.reconcile()["redispatched"] == 0
    env.advance(hours=1)
    stats = env.engine.reconcile()
    assert stats["redispatched"] == 1 and stats["dispatched"] == 1
    assert len(env.queue.stage_names()) == 2
    env.drain()
    assert env.view()["state"] == "completed"
    assert env.deliver(old) == "ack"  # the original, if it ever arrives, is stale
    assert env.transport.count("answer") == 1


def test_expired_lease_on_a_cancelled_run_frees_the_slot():
    env = started(ids=("Q01",))
    env.transport.answer = [Crash()]
    with pytest.raises(Crash):
        env.deliver(env.queue.stage_names()[0])
    env.engine.cancel(env.rid)
    other = None
    with pytest.raises(runs.ActiveRunExists):
        other = env.other("k2", ("Q02",))
    assert other is None  # the outstanding request still holds the in-flight lock
    env.advance(minutes=11)
    env.engine.reconcile()
    assert env.raw()["lease"] is None
    assert env.other("k3", ("Q02",))


def test_stage_path_constants_match_the_private_worker_contract():
    assert STAGE_PATH == "/internal/evaluation-stage"
