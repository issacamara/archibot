"""Durable dispatch, leases, controls and recovery for evaluation runs (design v2).

A run advances one stage of one item at a time. Every checkpoint (a saved attempt)
records, in the same Firestore transaction, the next *intent* on the run document: the
item and stage to process under a monotonically increasing dispatch revision. After the
checkpoint commits, the intent is sent to Cloud Tasks as `eval-{run}-{revision}`. A
crash or failed send leaves an unsent intent that `dispatch` (also called by the
recurring reconciliation task) sends later: no stage is lost or duplicated.

The worker (`handle_stage`) acknowledges stale, duplicate, paused and terminal work
without calling a provider, leases the current stage atomically (one question in
flight) and fences every write with the lease token. Before each external attempt it
rechecks the owner's controls, reserves a shared counter slot and marks the lease
`call_started`. A lease that expires after a call started means a response may have
been billed but never saved: the attempt is flagged `uncertain_attempt` for explicit
retry instead of being repeated.

Controls (pause, resume, cancel, retry) and recovery (quota waits, expired leases,
stuck tasks) are transactions on the same documents, so lifecycle rules live in one
place (`runs.TRANSITIONS`). No transaction is held open during a provider call.
"""

from __future__ import annotations

import logging
import secrets
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Literal, Protocol

from archibot.docstore import CommitExhausted, Tx
from archibot.quota import QuotaExhausted, Scope, UsageCounters
from archibot.routed import ProviderQuota, RateLimited
from archibot.runs import (
    ITEMS,
    RUNS,
    SLOTS,
    TERMINAL,
    TRANSITIONS,
    ActiveRunExists,
    Attempt,
    InvalidInput,
    NotFound,
    RunError,
    RunService,
    StaleWrite,
    StateConflict,
    _iso,
    _item_id,
    owner_key,
)

log = logging.getLogger(__name__)

STAGE_PATH = "/internal/evaluation-stage"
RECONCILE_PATH = "/internal/evaluation-reconcile"
WORKER = "evaluation_worker"  # collection: {"heartbeat": {"at": ...}}
LEASE_TTL_S = 600
STUCK_AFTER_S = (
    3600  # a dispatched task that never ran is replaced under a new revision
)
RECONCILE_EVERY_S = 300
QUOTA_SLACK_S = 5  # wake just after the UTC reset so the new day's counter is read
PROVIDER_BACKOFF_BASE_S = 900  # unknown provider reset: bounded exponential backoff
PROVIDER_BACKOFF_CAP_S = 6 * 3600
RATE_BACKOFF_BASE_S = 60  # short rate limit: 1, 2, 4, 8 min, or a longer Retry-After
WAKEABLE = ("queued", "running", "waiting_for_quota_reset")
UNPROCESSED = "unprocessed"

Decision = Literal["go", "ack", "retry"]


class Interrupted(Exception):
    """The owner paused or cancelled the run: no further external attempt is made."""

    def __init__(self, state: str):
        super().__init__(state)
        self.state = state


class TaskQueue(Protocol):
    def enqueue(
        self,
        name: str,
        path: str,
        payload: dict,
        schedule_time: datetime | None = None,
    ) -> None:
        """Create the task; one that already exists counts as created, because names
        are deterministic per dispatch revision."""
        ...


class StageRunner(Protocol):
    def run(
        self,
        stage: str,
        svc,
        owner: str,
        run: dict,
        item: dict,
        counters: UsageCounters,
    ) -> dict | None:
        """Process one stage. It saves exactly one attempt through `svc.record_attempt`
        (judge or answer, success or recorded failure). QuotaExhausted, ProviderQuota,
        RateLimited and Interrupted propagate: nothing is recorded because no attempt
        completed."""
        ...


def _parse(ts: str) -> datetime:
    return datetime.fromisoformat(ts)


def _bump(
    run: dict, question_id: str, stage: str, not_before: str | None = None
) -> None:
    rev = run["dispatch_revision"] + 1
    run["dispatch_revision"] = rev
    run["intent"] = {
        "revision": rev,
        "question_id": question_id,
        "stage": stage,
        "not_before": not_before,
    }


class _Leased:
    """What `judging.judge_item` and the answer stage see as the run service: reads pass
    through and every checkpoint is fenced by the lease and records the next intent."""

    def __init__(self, svc: RunService, engine: Engine, token: str):
        self._svc, self._engine, self._token = svc, engine, token

    def get(self, owner, run_id):
        return self._svc.get(owner, run_id)

    def get_item(self, owner, run_id, question_id):
        return self._svc.get_item(owner, run_id, question_id)

    def record_attempt(
        self, owner, run_id, question_id, attempt, expected_revision, next_stage
    ):
        return self._svc.record_attempt(
            owner,
            run_id,
            question_id,
            attempt,
            expected_revision,
            next_stage,
            within=self._engine._checkpoint(self._token),
        )


class _GuardedCounters:
    """Counters that recheck the owner's controls before each external attempt and mark
    the lease once an attempt may have reached the provider."""

    def __init__(self, engine: Engine, counters: UsageCounters, run_id, token):
        self._engine, self._counters = engine, counters
        self._run_id, self._token, self._marked = run_id, token, False

    def reserve(self, scope: Scope) -> None:
        self._engine._before_attempt(self._run_id, self._token)
        self._counters.reserve(scope)
        if not self._marked:
            self._engine._mark_call(self._run_id, self._token)
            self._marked = True

    def used(self):
        return self._counters.used()


class Engine:
    def __init__(
        self,
        svc: RunService,
        queue: TaskQueue,
        owner: str,
        runner: StageRunner | None = None,
        counters: UsageCounters | None = None,
        *,
        now: Callable[[], datetime] = lambda: datetime.now(UTC),
        new_token: Callable[[], str] = lambda: secrets.token_hex(16),
        lease_ttl_s: int = LEASE_TTL_S,
        stuck_after_s: int = STUCK_AFTER_S,
        reconcile_every_s: int = RECONCILE_EVERY_S,
    ):
        """`runner` and `counters` are only needed by the worker; the API process builds
        an engine with a queue alone for controls and dispatch."""
        self._svc, self._queue, self._owner = svc, queue, owner
        self._owner_id = owner_key(owner)
        self._runner, self._counters = runner, counters
        self._now, self._new_token = now, new_token
        self._lease_ttl = lease_ttl_s
        self._stuck_after, self._every = stuck_after_s, reconcile_every_s
        self._scheduled_slot = 0

    @property
    def _store(self):
        return self._svc._store

    # -- transactional building blocks -----------------------------------------

    def _run(self, tx: Tx, run_id: str) -> dict | None:
        run = tx.get(RUNS, run_id)
        if not run or run.get("tombstoned") or run["owner"] != self._owner_id:
            return None
        return run

    def _owned(self, tx: Tx, run_id: str) -> dict:
        run = self._run(tx, run_id)
        if run is None:
            raise NotFound(run_id)
        return run

    def _touch(self, run: dict) -> None:
        run["updated_at"] = _iso(self._now())

    def _release_slot(self, tx: Tx, run: dict) -> None:
        slot = tx.get(SLOTS, self._owner_id) or {}
        if slot.get("run_id") == run["id"]:
            tx.set(SLOTS, self._owner_id, {"run_id": None})

    def _move(
        self,
        tx: Tx,
        run: dict,
        state: str,
        resume_at: str | None = None,
        error_code: str | None = None,
    ) -> None:
        """Change state under the lifecycle table and keep the active slot in step. A
        terminal run keeps the slot while a request is in flight (in-flight lock)."""
        if state != run["state"] and state not in TRANSITIONS[run["state"]]:
            raise StateConflict(f"a {run['state']} run cannot become {state}")
        slot = tx.get(SLOTS, self._owner_id) or {}
        if state not in TERMINAL:
            if slot.get("run_id") not in (None, run["id"]):
                raise ActiveRunExists(slot["run_id"])
            tx.set(SLOTS, self._owner_id, {"run_id": run["id"]})
        elif slot.get("run_id") == run["id"] and not run.get("lease"):
            tx.set(SLOTS, self._owner_id, {"run_id": None})
        run.update(state=state, resume_at=resume_at, error_code=error_code)
        run["revision"] += 1
        self._touch(run)

    def _target(
        self, tx: Tx, run: dict, changed: dict[str, dict]
    ) -> tuple[str, str] | None:
        """The first selected item that still has work, in selection order. Items
        parked on a recorded failure wait for an explicit retry; unprocessed ones never
        run. `changed` holds items this transaction modified but has not committed."""
        for qid in run["question_ids"]:
            item = changed.get(qid) or tx.get(ITEMS, _item_id(run["id"], qid))
            if (
                item
                and item["stage"] in ("answer", "judge")
                and not item.get("parked")
                and not item.get(UNPROCESSED)
            ):
                return qid, item["stage"]
        return None

    def _finalize(self, tx: Tx, run: dict, changed: dict[str, dict]) -> None:
        def stage_of(qid: str) -> str | None:
            item = changed.get(qid) or tx.get(ITEMS, _item_id(run["id"], qid))
            return (item or {}).get("stage")

        done = all(stage_of(q) == "complete" for q in run["question_ids"])
        run["intent"] = None
        self._move(tx, run, "completed" if done else "completed_with_errors")

    def _advance(
        self, tx: Tx, run: dict, changed: dict[str, dict] | None = None
    ) -> None:
        """After a checkpoint, recovery or control: settle a cancelled run, finish a
        run with no work left, or record the next intent. A paused or waiting run keeps
        its next stage; the explicit resume (or the wake) dispatches it."""
        changed = changed or {}
        if run["state"] == "cancelled":
            for item in changed.values():
                item[UNPROCESSED] = item["stage"] != "complete"
            run["intent"] = None
            self._release_slot(tx, run)
            return
        target = self._target(tx, run, changed)
        if target is None:
            if run["state"] in ("queued", "running"):
                self._finalize(tx, run, changed)
            else:  # paused: finish when the owner resumes
                run["intent"] = None
            return
        waiting = run["state"] == "waiting_for_quota_reset"
        not_before = (run.get("intent") or {}).get("not_before") if waiting else None
        _bump(run, *target, not_before=not_before)

    def _checkpoint(self, token: str | None) -> Callable[[Tx, dict, dict], None]:
        """The `within` hook of `RunService.record_attempt`: fence the lease, park an
        item
        on a recorded failure, clear the lease and record the next intent."""

        def within(tx: Tx, run: dict, item: dict) -> None:
            lease = run.get("lease")
            if token is not None and (not lease or lease["token"] != token):
                raise StaleWrite("the stage lease was lost")
            failed = bool(item["attempts"][-1].get("error_kind"))
            item["parked"] = failed
            run["lease"] = None
            if not failed:
                run["quota_waits"] = 0
                # per stage: a good answer says nothing about a throttled judge
                run.get("rate_waits", {}).pop(item["attempts"][-1]["stage"], None)
            self._touch(run)
            self._advance(tx, run, {item["question_id"]: item})
            tx.set(RUNS, run["id"], run)

        return within

    # -- sending ---------------------------------------------------------------

    def dispatch(self, run_id: str) -> bool:
        """Send the run's unsent intent to Cloud Tasks (idempotent). A paused or
        terminal
        run keeps its intent. Failures are logged and left for reconciliation."""
        try:
            self._ensure_reconciler()
            run = self._store.transact(lambda tx: self._run(tx, run_id))
            if not run or not run.get("intent") or run["state"] not in WAKEABLE:
                return False
            intent = run["intent"]
            if intent["revision"] <= run["dispatched"]:
                return False
            not_before = intent["not_before"]
            self._queue.enqueue(
                f"eval-{run_id}-{intent['revision']}",
                STAGE_PATH,
                {
                    "run_id": run_id,
                    "item_id": intent["question_id"],
                    "stage": intent["stage"],
                    "revision": intent["revision"],
                },
                _parse(not_before) if not_before else None,
            )

            def mark(tx: Tx):
                fresh = self._run(tx, run_id)
                if fresh and fresh["dispatched"] < intent["revision"]:
                    fresh["dispatched"] = intent["revision"]
                    fresh["dispatched_at"] = _iso(self._now())
                    tx.set(RUNS, run_id, fresh)

            self._store.transact(mark)
            return True
        except Exception as e:  # reconciliation sends it later
            log.error("dispatch_failed run=%s type=%s", run_id, type(e).__name__)
            return False

    def _ensure_reconciler(self) -> None:
        """Schedule the next reconciliation task (one per interval slot, so repeats are
        no-ops). Called before work and before acknowledging a reconciliation."""
        now = self._now()
        slot = int(now.timestamp() // self._every) + 1
        if slot == self._scheduled_slot:
            return
        self._queue.enqueue(
            f"eval-reconcile-{slot}",
            RECONCILE_PATH,
            {},
            datetime.fromtimestamp(slot * self._every, UTC),
        )
        self._scheduled_slot = slot

    # -- worker ----------------------------------------------------------------

    def _begin(self, run_id: str, qid: str, stage: str, revision: int):
        """Lease the current stage, or say why not: (decision, token, run, item)."""
        token = self._new_token()
        now = self._now()

        def tx_fn(tx: Tx):
            run = self._run(tx, run_id)
            if run is None:
                return "ack", None, None, None
            intent = run.get("intent")
            if (
                not intent
                or intent["revision"] != revision
                or (intent["question_id"], intent["stage"]) != (qid, stage)
            ):
                return "ack", None, None, None  # stale or duplicate
            if run["state"] not in WAKEABLE:
                return "ack", None, None, None  # paused keeps its intent for resume
            if intent["not_before"] and now < _parse(intent["not_before"]):
                return "retry", None, None, None
            lease = run.get("lease")
            if lease:
                if now < _parse(lease["expires_at"]):
                    return "retry", None, None, None  # one question in flight
                self._expire_lease(tx, run)
                tx.set(RUNS, run_id, run)
                return "ack", None, None, None  # recovery recorded a fresh intent
            item = tx.get(ITEMS, _item_id(run_id, qid))
            if (
                not item
                or item["stage"] != stage
                or item.get("parked")
                or item.get(UNPROCESSED)
            ):
                return "ack", None, None, None
            if run["state"] != "running":
                self._move(tx, run, "running")
            run["lease"] = {
                "token": token,
                "question_id": qid,
                "stage": stage,
                "revision": revision,
                "expires_at": _iso(now + timedelta(seconds=self._lease_ttl)),
                "call_started": False,
            }
            tx.set(RUNS, run_id, run)
            return "go", token, run, item

        return self._store.transact(tx_fn)

    def _before_attempt(self, run_id: str, token: str) -> None:
        def tx_fn(tx: Tx):
            run = self._run(tx, run_id)
            lease = run and run.get("lease")
            if not lease or lease["token"] != token:
                raise StaleWrite("the stage lease was lost")
            if run["state"] != "running":
                raise Interrupted(run["state"])

        self._store.transact(tx_fn)

    def _mark_call(self, run_id: str, token: str) -> None:
        def tx_fn(tx: Tx):
            run = self._run(tx, run_id)
            lease = run and run.get("lease")
            if not lease or lease["token"] != token:
                raise StaleWrite("the stage lease was lost")
            lease["call_started"] = True
            tx.set(RUNS, run_id, run)

        self._store.transact(tx_fn)

    def _release(self, run_id: str, token: str) -> None:
        """Drop the lease without recording an attempt (nothing completed). A cancelled
        run is settled: its unfinished stages become unprocessed and the slot frees."""

        def tx_fn(tx: Tx):
            run = self._run(tx, run_id)
            lease = run and run.get("lease")
            if not lease or lease["token"] != token:
                return
            run["lease"] = None
            if run["state"] == "cancelled":
                self._mark_unprocessed(tx, run)
                self._release_slot(tx, run)
            self._touch(run)
            tx.set(RUNS, run_id, run)

        self._store.transact(tx_fn)

    def _mark_unprocessed(self, tx: Tx, run: dict) -> None:
        for qid in run["question_ids"]:
            item = tx.get(ITEMS, _item_id(run["id"], qid))
            if item and item["stage"] != "complete" and not item.get(UNPROCESSED):
                item[UNPROCESSED] = True
                tx.set(ITEMS, _item_id(run["id"], qid), item)

    def _wait(
        self,
        run_id: str,
        token: str,
        resume_at: datetime,
        rate: bool = False,
    ) -> None:
        """Save progress and wake the same stage at `resume_at` under a new revision."""
        if resume_at.microsecond:
            # Cloud Tasks gets whole seconds: rounding down would deliver before
            # `not_before`, and that 503 costs the queue's 660 s retry spacing
            resume_at = resume_at.replace(microsecond=0) + timedelta(seconds=1)

        def tx_fn(tx: Tx):
            run = self._run(tx, run_id)
            lease = run and run.get("lease")
            if not lease or lease["token"] != token:
                raise StaleWrite("the stage lease was lost")
            run["lease"] = None
            if run["state"] == "running":
                self._move(
                    tx, run, "waiting_for_quota_reset", resume_at=_iso(resume_at)
                )
                if rate:
                    waits = run.setdefault("rate_waits", {})
                    waits[lease["stage"]] = waits.get(lease["stage"], 0) + 1
                else:
                    run["quota_waits"] += 1
                _bump(run, lease["question_id"], lease["stage"], _iso(resume_at))
            elif run["state"] == "cancelled":
                self._mark_unprocessed(tx, run)
                self._release_slot(tx, run)
            self._touch(run)
            tx.set(RUNS, run_id, run)

        self._store.transact(tx_fn)

    def handle_stage(
        self, run_id: str, item_id: str, stage: str, revision: int
    ) -> Literal["ack", "retry"]:
        """One queue delivery: 'ack' (204) or 'retry' (503). Duplicate, stale, paused
        and
        terminal work is acknowledged without a provider call."""
        if self._runner is None or self._counters is None:
            raise RuntimeError("this engine has no stage runner")
        decision, token, run, item = self._begin(run_id, item_id, stage, revision)
        if decision != "go":
            if decision == "ack":
                self.dispatch(run_id)  # a committed checkpoint may still be unsent
            return decision  # type: ignore[return-value]
        svc = _Leased(self._svc, self, token)
        counters = _GuardedCounters(self, self._counters, run_id, token)
        try:
            self._runner.run(stage, svc, self._owner, run, item, counters)
        except QuotaExhausted as e:
            self._wait(run_id, token, e.resets_at + timedelta(seconds=QUOTA_SLACK_S))
        except ProviderQuota:
            wait = min(
                PROVIDER_BACKOFF_BASE_S * 2 ** run["quota_waits"],
                PROVIDER_BACKOFF_CAP_S,
            )
            self._wait(run_id, token, self._now() + timedelta(seconds=wait))
        except RateLimited as e:
            wait = min(
                max(
                    RATE_BACKOFF_BASE_S * 2 ** run.get("rate_waits", {}).get(stage, 0),
                    e.retry_after or 0,
                ),
                PROVIDER_BACKOFF_CAP_S,
            )
            resume_at = self._now() + timedelta(seconds=wait)
            self._wait(run_id, token, resume_at, rate=True)
        except Interrupted:
            self._release(run_id, token)
        except (StaleWrite, NotFound):
            log.info("stage_fenced run=%s stage=%s", run_id, stage)
        except Exception as e:
            log.error(
                "stage_failed run=%s stage=%s type=%s", run_id, stage, type(e).__name__
            )
            if not self._call_started(run_id, token):
                self._release(run_id, token)
            return "retry"  # a started call stays leased: expiry flags it uncertain
        self.dispatch(run_id)
        return "ack"

    def _call_started(self, run_id: str, token: str) -> bool:
        run = self._store.transact(lambda tx: self._run(tx, run_id))
        lease = run and run.get("lease")
        return bool(lease and lease["token"] == token and lease["call_started"])

    # -- recovery --------------------------------------------------------------

    def _expire_lease(self, tx: Tx, run: dict) -> None:
        """A lease outlived its request. If a provider call had started, its result is
        unknown, so the attempt is flagged for explicit retry (never repeated blindly);
        otherwise the same stage is simply dispatched again."""
        lease = run["lease"]
        run["lease"] = None
        item = tx.get(ITEMS, _item_id(run["id"], lease["question_id"]))
        if lease["call_started"] and item and item["stage"] == lease["stage"]:
            cfg = run["configuration"]
            model = cfg["answer_model" if lease["stage"] == "answer" else "judge_model"]
            att = Attempt(
                stage=lease["stage"],
                requested_model=model,
                index_version=run["index_version"],
                error_kind="uncertain_attempt",
            )
            item["attempts"] = [*item["attempts"], att.model_dump(mode="json")]
            item["revision"] += 1
            item["parked"] = True
            tx.set(ITEMS, _item_id(run["id"], lease["question_id"]), item)
            log.warning("attempt_uncertain run=%s stage=%s", run["id"], lease["stage"])
        self._touch(run)
        self._advance(tx, run, {item["question_id"]: item} if item else None)

    def reconcile(self) -> dict:
        """Recurring task: schedule the successor, finish purging deleted runs, recover
        expired leases, send unsent intents, replace tasks that never ran, and write
        the heartbeat."""
        self._ensure_reconciler()  # first: the chain survives a failure below
        stats = {"recovered": 0, "dispatched": 0, "redispatched": 0, "purged": 0}
        now = self._now()
        try:  # deleted runs: finish the asynchronous purge of their items
            stats["purged"] = self._svc.purge_tombstoned(self._owner)
        except Exception as e:  # never blocks lease recovery or dispatch
            log.error("purge_error type=%s", type(e).__name__)
        for found in self._store.find(RUNS, "owner", self._owner_id):
            if found.get("tombstoned") or not (
                found["state"] in WAKEABLE
                or found["state"] == "paused"
                or found.get("lease")
            ):
                continue
            run_id = found["id"]

            def tx_fn(tx: Tx, run_id=run_id):
                run = self._run(tx, run_id)
                if not run:
                    return None
                lease = run.get("lease")
                if lease and now >= _parse(lease["expires_at"]):
                    self._expire_lease(tx, run)
                    tx.set(RUNS, run_id, run)
                    return "recovered"
                intent = run.get("intent")
                if (
                    not lease
                    and intent
                    and run["state"] in WAKEABLE
                    and run["dispatched"] >= intent["revision"]
                    and self._idle_since(run, intent)
                    + timedelta(seconds=self._stuck_after)
                    <= now
                ):
                    _bump(
                        run,
                        intent["question_id"],
                        intent["stage"],
                        intent["not_before"],
                    )
                    tx.set(RUNS, run_id, run)
                    return "redispatched"
                return None

            what = self._store.transact(tx_fn)
            if what:
                stats[what] += 1
            if self.dispatch(run_id):
                stats["dispatched"] += 1
        self._store.transact(
            lambda tx: tx.set(WORKER, "heartbeat", {"at": _iso(now), **stats})
        )
        log.info("reconcile %s", " ".join(f"{k}={v}" for k, v in stats.items()))
        return stats

    def _idle_since(self, run: dict, intent: dict) -> datetime:
        marks = (
            [_parse(run["dispatched_at"])]
            if run.get("dispatched_at")
            else [self._now()]
        )
        if intent["not_before"]:
            marks.append(_parse(intent["not_before"]))
        return max(marks)

    # -- owner controls --------------------------------------------------------

    def _control(self, run_id: str, fn: Callable[[Tx, dict], None]) -> dict:
        def tx_fn(tx: Tx):
            run = self._owned(tx, run_id)
            fn(tx, run)
            tx.set(RUNS, run_id, run)
            return run

        committed = self._store.transact(tx_fn)
        # The action is committed: nothing below may raise a RunError or
        # CommitExhausted, or the caller would take the action for refused and
        # release its Idempotency-Key.
        self.dispatch(run_id)
        try:
            return self._svc.get(self._owner, run_id)
        except (RunError, CommitExhausted):  # deleted concurrently, or the store is
            # busy: report the committed state
            return self._svc._view(committed, self._store.find(ITEMS, "run_id", run_id))

    def pause(self, run_id: str) -> dict:
        """Hold the run; the stage in flight finishes and is saved, then nothing is
        dispatched until `resume`."""

        def fn(tx, run):
            if run["state"] == "paused":
                return
            if run["state"] not in WAKEABLE:
                raise StateConflict(f"a {run['state']} run cannot be paused")
            self._move(tx, run, "paused")

        return self._control(run_id, fn)

    def resume(self, run_id: str) -> dict:
        def fn(tx, run):
            if run["state"] in ("queued", "running", "waiting_for_quota_reset"):
                return  # already going, or waiting for its reset
            if run["state"] != "paused":
                raise StateConflict(f"a {run['state']} run cannot be resumed")
            self._move(tx, run, "running")
            self._advance(tx, run)

        return self._control(run_id, fn)

    def cancel(self, run_id: str) -> dict:
        """End the run for good: no new call starts, the in-flight result is kept once,
        unfinished stages become unprocessed."""

        def fn(tx, run):
            if run["state"] == "cancelled":
                return
            if run["state"] not in WAKEABLE and run["state"] != "paused":
                raise StateConflict(f"a {run['state']} run cannot be cancelled")
            run["intent"] = None
            self._move(tx, run, "cancelled")
            self._mark_unprocessed(tx, run)

        return self._control(run_id, fn)

    def retry(self, run_id: str, item_ids: list[str] | None = None) -> dict:
        """Re-queue failed or pending stages only (including an uncertain attempt). The
        successful stages and answers are never repeated."""

        def fn(tx, run):
            if run["state"] in ("completed", "cancelled"):
                raise StateConflict(f"a {run['state']} run has nothing to retry")
            wanted = item_ids if item_ids is not None else run["question_ids"]
            if item_ids is not None and (
                len(set(item_ids)) != len(item_ids)
                or not set(item_ids) <= set(run["question_ids"])
            ):
                raise InvalidInput("unknown or duplicate item")
            parked = []
            for qid in wanted:
                item = tx.get(ITEMS, _item_id(run["id"], qid))
                if item and item.get("parked") and item["stage"] != "complete":
                    item["parked"] = False
                    parked.append((qid, item))
            if not parked or (item_ids is not None and len(parked) != len(item_ids)):
                raise StateConflict("no failed or pending stage matches")
            for qid, item in parked:
                tx.set(ITEMS, _item_id(run["id"], qid), item)
            changed = dict(parked)
            run["rate_waits"] = {}  # an explicit retry may wait again
            if run["state"] == "completed_with_errors":
                self._move(tx, run, "queued")
                self._advance(tx, run, changed)
            elif run["state"] in ("queued", "running") and not run.get("lease"):
                self._advance(tx, run, changed)  # idle: pick the item up now
            # in flight, paused or waiting: the next checkpoint or resume finds it

        return self._control(run_id, fn)
