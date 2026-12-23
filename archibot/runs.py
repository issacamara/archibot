"""Durable evaluation runs: snapshots, owner-scoped history, evidence and deletion.

Firestore layout (see docs/architecture/evaluation/contracts.md):

  evaluation_runs/{run}            Run: state, configuration snapshot, pinned index
  evaluation_items/{run}:{qid}     Item: question snapshot, stage, attempts, review
  evaluation_slots/{owner}         {run_id}: the single active-run slot
  evaluation_idempotency/{hash}    {body_hash, run_id} for POST /evaluations replays
  evaluation_index_pins/{version}  see archibot.index_pins

Every lookup is scoped to the verified owner (stored as a hash); another owner's or a
deleted run is `NotFound`. Starting a run snapshots the settings, the selected bank
items and the current index version in one transaction, so later setting, bank or
index changes never alter it. Deleting tombstones the run first, so stale writers are
refused while items are purged and index references released.
"""

from __future__ import annotations

import base64
import hashlib
import json
import logging
import uuid
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from archibot import index_pins
from archibot.docstore import DocStore, Tx
from archibot.evaluation import QuestionBank
from archibot.preferences import Preferences

RUNS, ITEMS, SLOTS, IDEM = (
    "evaluation_runs",
    "evaluation_items",
    "evaluation_slots",
    "evaluation_idempotency",
)
log = logging.getLogger(__name__)

ACTIVE = frozenset({"queued", "running", "paused", "waiting_for_quota_reset"})
TERMINAL = frozenset({"completed", "completed_with_errors", "cancelled"})
STATES = ACTIVE | TERMINAL
Stage = Literal["answer", "judge", "complete"]
# Lifecycle (contracts.md): only these moves are legal. Completed and cancelled runs
# never restart; completed_with_errors reacquires the slot only for an explicit retry.
TRANSITIONS: dict[str, frozenset[str]] = {
    "queued": frozenset(
        {"running", "paused", "waiting_for_quota_reset", "cancelled"} | TERMINAL
    ),
    "running": frozenset(
        {"queued", "paused", "waiting_for_quota_reset", "cancelled"} | TERMINAL
    ),
    "paused": frozenset({"queued", "running", "cancelled"}),
    "waiting_for_quota_reset": frozenset({"running", "paused", "cancelled"}),
    "completed": frozenset(),
    "completed_with_errors": frozenset({"queued"}),
    "cancelled": frozenset(),
}
# Worker bookkeeping that is never part of the public Run.
INTERNAL = frozenset(
    {"owner", "tombstoned", "intent", "dispatched", "dispatch_revision", "lease"}
    | {"quota_waits", "rate_waits", "dispatched_at", "dispatch_failed"}
)


class RunError(Exception):
    """Base class; the API layer (#97) maps subclasses to 404/409/422."""


class NotFound(RunError):
    pass


class ActiveRunExists(RunError):
    pass


class IdempotencyConflict(RunError):
    pass


class StateConflict(RunError):
    pass


class StaleWrite(RunError):
    pass


class InvalidInput(RunError):
    pass


class IndexUnavailable(StateConflict):
    """No current index, or it is being replaced; the API reports it as not ready."""


class Retrieved(BaseModel):
    model_config = ConfigDict(extra="forbid")

    passage_id: str
    score: float


class Attempt(BaseModel):
    """One answer or judge attempt. Passages are referenced by id, never copied."""

    model_config = ConfigDict(extra="forbid")

    stage: Literal["answer", "judge"]
    response_type: str | None = None
    text: str | None = None
    citations: list[str] = []
    retrieved: list[Retrieved] = []
    index_version: str | None = None
    requested_model: str
    actual_model: str | None = None
    actual_model_version: str | None = None
    fallback_reasons: list[str] = []
    usage: dict[str, int | float] = {}
    cost: float | None = None
    error_kind: str | None = None
    assessment: dict | None = None  # validated judge JSON, owned by the judging stage


class Review(BaseModel):
    model_config = ConfigDict(extra="forbid")

    verdict: Literal["pass", "fail"] | None = None
    note: Annotated[str, Field(max_length=10_000)] = ""
    version: int = 0


MAX_KEY = 200


def check_key(key: str | None) -> str:
    """An Idempotency-Key must be non-blank printable text of at most 200 characters."""
    if not key or not key.strip() or len(key) > MAX_KEY or not key.isprintable():
        raise InvalidInput("Idempotency-Key must be 1 to 200 printable characters")
    return key


def owner_key(owner: str) -> str:
    return hashlib.sha256(owner.strip().lower().encode()).hexdigest()


def _iso(t: datetime) -> str:
    return t.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def _body_hash(body: dict) -> str:
    return hashlib.sha256(json.dumps(body, sort_keys=True).encode()).hexdigest()


def _decode_cursor(cursor: str) -> tuple[str, str]:
    """A cursor is base64 JSON `[created_at, id]`; any other shape is invalid input."""
    try:
        value = json.loads(base64.urlsafe_b64decode(cursor.encode("ascii")))
    except (ValueError, TypeError):
        raise InvalidInput("invalid cursor") from None
    if (
        not isinstance(value, list)
        or len(value) != 2
        or not all(isinstance(v, str) for v in value)
    ):
        raise InvalidInput("invalid cursor")
    return value[0], value[1]


def _action_key_id(owner_id: str, run_id: str, key: str) -> str:
    return hashlib.sha256(f"act:{owner_id}:{run_id}:{key}".encode()).hexdigest()


def _item_id(run_id: str, question_id: str) -> str:
    return f"{run_id}:{question_id}"


class RunService:
    def __init__(
        self,
        store: DocStore,
        bank: QuestionBank,
        read_current_index: Callable[[], str | None],
        now: Callable[[], datetime] = lambda: datetime.now(UTC),
        new_id: Callable[[], str] = lambda: uuid.uuid4().hex,
    ):
        self._store, self._bank = store, bank
        self._current_index, self._now, self._new_id = read_current_index, now, new_id

    # -- start ----------------------------------------------------------------------

    def start(
        self,
        owner: str,
        idempotency_key: str,
        bank_version: str,
        question_ids: list[str],
        answer_model: str,
        judge_model: str,
        settings: Preferences,
    ) -> dict:
        """Create a queued run, or return the existing one for a repeated key and body.

        `settings` is the owner's current preferences document; it is copied into the
        run, so later edits do not change it."""
        check_key(idempotency_key)
        if bank_version != self._bank.bank_version:
            raise InvalidInput("bank_version is not the current bank")
        try:
            selected = self._bank.select(question_ids)
        except ValueError as e:
            raise InvalidInput(str(e)) from None
        body = {
            "bank_version": bank_version,
            "question_ids": list(question_ids),
            "answer_model": answer_model,
            "judge_model": judge_model,
        }
        owner_id = owner_key(owner)
        idem_id = hashlib.sha256(f"{owner_id}:{idempotency_key}".encode()).hexdigest()

        for _ in range(3):  # a rotation can race the pin; re-read the current index
            index_version = self._current_index()
            if not index_version:
                raise IndexUnavailable("no current index")
            try:
                run_id = self._store.transact(
                    lambda tx, v=index_version: self._start_tx(
                        tx, owner_id, idem_id, body, selected, settings, v
                    )
                )
                break
            except index_pins.IndexClaimed:
                continue
        else:
            raise IndexUnavailable("the index is being replaced; retry")
        return self.get(owner, run_id)

    def _start_tx(
        self, tx: Tx, owner_id, idem_id, body, selected, settings, index_version
    ):
        body_hash = _body_hash(body)
        prior = tx.get(IDEM, idem_id)
        if prior:
            if prior["body_hash"] != body_hash:
                raise IdempotencyConflict("Idempotency-Key was used with another body")
            # A replay returns the same run. Once that run was deleted the key is
            # spent: NotFound, never a second run created behind the owner's back.
            self._run_doc(tx, owner_id, prior["run_id"])
            return prior["run_id"]
        slot = tx.get(SLOTS, owner_id)
        if slot and slot.get("run_id"):
            raise ActiveRunExists(slot["run_id"])
        run_id = self._new_id()
        now = _iso(self._now())
        tx.set(
            RUNS,
            run_id,
            {
                "id": run_id,
                "owner": owner_id,
                "state": "queued",
                "created_at": now,
                "updated_at": now,
                "revision": 0,
                "bank_version": body["bank_version"],
                "index_version": index_version,
                "question_ids": body["question_ids"],
                "configuration": {
                    "answer_model": body["answer_model"],
                    "judge_model": body["judge_model"],
                    "favorites": list(settings.favorites),
                    "free_fallbacks": list(settings.free_fallbacks),
                    "paid_opt_in": settings.paid_opt_in,
                    "settings_version": settings.version,
                },
                "resume_at": None,
                "error_code": None,
                "tombstoned": False,
                # worker bookkeeping (archibot.engine): the next stage to dispatch,
                # recorded in this same transaction, and the in-flight lease
                "intent": {
                    "revision": 1,
                    "question_id": selected[0].id,
                    "stage": "answer",
                    "not_before": None,
                },
                "dispatch_revision": 1,
                "dispatched": 0,
                "dispatched_at": None,
                "lease": None,
                "quota_waits": 0,
                "rate_waits": {},  # stage -> consecutive waits
            },
        )
        for q in selected:
            tx.set(
                ITEMS,
                _item_id(run_id, q.id),
                {
                    "run_id": run_id,
                    "owner": owner_id,
                    "question_id": q.id,
                    "question": q.model_dump(mode="json", exclude_none=True),
                    "stage": "answer",
                    "revision": 0,
                    "attempts": [],
                    "review": None,
                },
            )
        tx.set(SLOTS, owner_id, {"run_id": run_id})
        tx.set(IDEM, idem_id, {"body_hash": body_hash, "run_id": run_id})
        index_pins.pin(tx, index_version, run_id)
        return run_id

    # -- reads ----------------------------------------------------------------------

    def _run_doc(self, tx: Tx, owner_id: str, run_id: str) -> dict:
        doc = tx.get(RUNS, run_id)
        if not doc or doc["owner"] != owner_id or doc["tombstoned"]:
            raise NotFound(run_id)
        return doc

    def _view(self, doc: dict, items: list[dict]) -> dict:
        done = sum(1 for i in items if i["stage"] == "complete")
        public = {k: v for k, v in doc.items() if k not in INTERNAL}
        return {
            **public,
            "completed": done,
            "pending": len(items) - done,
        }

    def get(self, owner: str, run_id: str) -> dict:
        owner_id = owner_key(owner)
        doc = self._store.transact(lambda tx: self._run_doc(tx, owner_id, run_id))
        return self._view(doc, self._store.find(ITEMS, "run_id", run_id))

    def list(self, owner: str, limit: int = 20, cursor: str | None = None) -> dict:
        """Newest first. A cursor is opaque and only valid for the same owner's list."""
        if not 1 <= limit <= 100:
            raise InvalidInput("limit must be 1 to 100")
        owner_id = owner_key(owner)
        runs = [
            r for r in self._store.find(RUNS, "owner", owner_id) if not r["tombstoned"]
        ]
        runs.sort(key=lambda r: (r["created_at"], r["id"]), reverse=True)
        if cursor:
            after = _decode_cursor(cursor)
            runs = [r for r in runs if (r["created_at"], r["id"]) < after]
        page = runs[:limit]
        nxt = None
        if len(runs) > limit:
            last = page[-1]
            nxt = base64.urlsafe_b64encode(
                json.dumps([last["created_at"], last["id"]]).encode()
            ).decode()
        views = [
            self._view(r, self._store.find(ITEMS, "run_id", r["id"])) for r in page
        ]
        return {"runs": views, "next_cursor": nxt}

    def detail(self, owner: str, run_id: str) -> tuple[dict, list[dict]]:
        """The run view and all its items in selection order (one query, not 70)."""
        view = self.get(owner, run_id)
        by_id = {
            i["question_id"]: {k: v for k, v in i.items() if k != "owner"}
            for i in self._store.find(ITEMS, "run_id", run_id)
        }
        return view, [by_id[q] for q in view["question_ids"] if q in by_id]

    def get_item(self, owner: str, run_id: str, question_id: str) -> dict:
        owner_id = owner_key(owner)

        def tx_fn(tx):
            self._run_doc(tx, owner_id, run_id)
            item = tx.get(ITEMS, _item_id(run_id, question_id))
            if not item:
                raise NotFound(question_id)
            return item

        item = self._store.transact(tx_fn)
        return {k: v for k, v in item.items() if k != "owner"}

    def review_item(
        self,
        owner: str,
        run_id: str,
        question_id: str,
        expected_version: int,
        changes: dict,
    ) -> dict:
        """Compare-and-set the owner's review (`verdict` and/or `note`). A stale version
        is `StaleWrite`. The item's evidence revision is untouched, so a review never
        fences or is fenced by the worker; both attempts and review are kept."""
        if not changes or not set(changes) <= {"verdict", "note"}:
            raise InvalidInput("give a verdict or a note")
        owner_id = owner_key(owner)

        def tx_fn(tx):
            self._run_doc(tx, owner_id, run_id)
            item = tx.get(ITEMS, _item_id(run_id, question_id))
            if not item:
                raise NotFound(question_id)
            current = Review.model_validate(item.get("review") or {})
            if current.version != expected_version:
                raise StaleWrite(question_id)
            try:
                new = Review.model_validate(
                    {**current.model_dump(), **changes, "version": current.version + 1}
                )
            except ValidationError:
                raise InvalidInput("invalid review") from None
            item["review"] = new.model_dump()
            tx.set(ITEMS, _item_id(run_id, question_id), item)
            return item["review"]

        return self._store.transact(tx_fn)

    def claim_action(self, owner: str, run_id: str, key: str, body: dict) -> bool:
        """Claim this Idempotency-Key for the action in one transaction before it is
        applied. False: the caller owns the claim and must apply the action (and call
        `release_action` if that fails). True: the key already applied, or is applying,
        this exact action, so the caller returns the current run. The same key with
        another action is `IdempotencyConflict`. Concurrent same-key requests cannot
        both win the claim."""
        check_key(key)
        owner_id = owner_key(owner)
        h = _action_key_id(owner_id, run_id, key)

        def tx_fn(tx):
            self._run_doc(tx, owner_id, run_id)
            prior = tx.get(IDEM, h)
            if prior:
                if prior["body_hash"] != _body_hash(body):
                    raise IdempotencyConflict(
                        "Idempotency-Key was used with another action"
                    )
                return True
            tx.set(IDEM, h, {"body_hash": _body_hash(body), "run_id": run_id})
            return False

        return self._store.transact(tx_fn)

    def release_action(self, owner: str, run_id: str, key: str) -> None:
        """Drop a claim whose action failed, so the same key can be retried."""
        h = _action_key_id(owner_key(owner), run_id, key)
        self._store.transact(lambda tx: tx.delete(IDEM, h))

    # -- evidence -------------------------------------------------------------------

    def record_attempt(
        self,
        owner: str,
        run_id: str,
        question_id: str,
        attempt: dict | Attempt,
        expected_revision: int,
        next_stage: Stage,
        within: Callable[[Tx, dict, dict], None] | None = None,
    ) -> dict:
        """Persist an attempt and advance the item's stage in one transaction.

        `expected_revision` fences stale writers (`StaleWrite`). The write is accepted
        in any non-deleted state so the outstanding result of a cancelled run is kept,
        but never after deletion. Answer evidence must carry the run's pinned index
        version, and citations must come from the retrieved passages. `within(tx, run,
        item)` runs in the same transaction after the item is updated: the worker uses
        it to fence the lease and record the next intent with the checkpoint."""
        try:
            att = (
                attempt
                if isinstance(attempt, Attempt)
                else Attempt.model_validate(attempt)
            )
        except ValidationError as e:
            raise InvalidInput(f"attempt: {len(e.errors())} invalid field(s)") from None
        if next_stage not in ("answer", "judge", "complete"):
            raise InvalidInput("unknown stage")
        owner_id = owner_key(owner)

        def tx_fn(tx):
            run = self._run_doc(tx, owner_id, run_id)
            item = tx.get(ITEMS, _item_id(run_id, question_id))
            if not item:
                raise NotFound(question_id)
            if item["revision"] != expected_revision:
                raise StaleWrite(question_id)
            if att.stage == "answer" and att.error_kind is None:
                if att.index_version != run["index_version"]:
                    raise InvalidInput("evidence must use the run's pinned index")
                known = {r.passage_id for r in att.retrieved}
                if not set(att.citations) <= known:
                    raise InvalidInput("citation is not among the retrieved passages")
            item["attempts"] = [*item["attempts"], att.model_dump(mode="json")]
            item["stage"] = next_stage
            item["revision"] += 1
            if within:
                within(tx, run, item)
            tx.set(ITEMS, _item_id(run_id, question_id), item)
            return item

        item = self._store.transact(tx_fn)
        return {k: v for k, v in item.items() if k != "owner"}

    # -- state and deletion ---------------------------------------------------------

    def set_state(
        self,
        owner: str,
        run_id: str,
        state: str,
        resume_at: str | None = None,
        error_code: str | None = None,
    ) -> dict:
        """Move a run and keep the active slot in step: states that hold the slot keep
        it, terminal states release it once no request is in flight. Only the moves in
        `TRANSITIONS` are legal (`StateConflict` otherwise)."""
        if state not in STATES:
            raise InvalidInput("unknown state")
        owner_id = owner_key(owner)

        def tx_fn(tx):
            run = self._run_doc(tx, owner_id, run_id)
            if state != run["state"] and state not in TRANSITIONS[run["state"]]:
                raise StateConflict(f"a {run['state']} run cannot become {state}")
            slot = tx.get(SLOTS, owner_id) or {}
            if state in ACTIVE:
                if slot.get("run_id") not in (None, run_id):
                    raise ActiveRunExists(slot["run_id"])
                tx.set(SLOTS, owner_id, {"run_id": run_id})
            elif slot.get("run_id") == run_id and not run.get("lease"):
                # an outstanding request keeps the in-flight lock (contracts.md)
                tx.set(SLOTS, owner_id, {"run_id": None})
            run.update(
                state=state,
                resume_at=resume_at,
                error_code=error_code,
                updated_at=_iso(self._now()),
                revision=run["revision"] + 1,
            )
            tx.set(RUNS, run_id, run)

        self._store.transact(tx_fn)
        return self.get(owner, run_id)

    def delete(self, owner: str, run_id: str) -> None:
        """Tombstone a terminal run and release its index pin, then purge its items.
        Idempotent: `purge` finishes any run left tombstoned by an interruption."""
        self.tombstone(owner, run_id)
        self.purge(run_id)

    def tombstone(self, owner: str, run_id: str) -> None:
        """The owner-visible half of deletion: hide the run, refuse later writes and
        release the index pin. Purging items is left to `purge` or reconciliation."""
        owner_id = owner_key(owner)

        def tx_fn(tx):
            run = self._run_doc(tx, owner_id, run_id)
            if run["state"] not in TERMINAL:
                raise StateConflict("only terminal runs can be deleted")
            if run.get("lease"):  # the in-flight lock holds until the response settles
                raise StateConflict("an outstanding response must settle first")
            index_pins.unpin(tx, run["index_version"], run_id)
            tx.set(
                RUNS,
                run_id,
                {
                    "id": run_id,
                    "owner": owner_id,
                    "state": run["state"],
                    "index_version": run["index_version"],
                    "tombstoned": True,
                    "deleted_at": _iso(self._now()),
                },
            )

        self._store.transact(tx_fn)

    def purge(self, run_id: str) -> int:
        """Delete the items of a tombstoned run; returns how many were removed."""
        doc = self._store.transact(lambda tx: tx.get(RUNS, run_id))
        if not doc or not doc["tombstoned"]:
            raise StateConflict("run is not deleted")
        items = self._store.find(ITEMS, "run_id", run_id)
        for item in items:
            self._store.transact(
                lambda tx, i=item: tx.delete(ITEMS, _item_id(run_id, i["question_id"]))
            )
        return len(items)

    def purge_tombstoned(self, owner: str) -> int:
        """Reconciliation: finish purging this owner's deleted runs."""
        rows = self._store.find(RUNS, "owner", owner_key(owner))
        total = 0
        for r in rows:
            if r.get("tombstoned"):
                try:
                    total += self.purge(r["id"])
                except Exception as e:  # one failure must not block the others
                    log.error("purge_failed run=%s type=%s", r["id"], type(e).__name__)
        return total
