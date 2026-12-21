"""/api/evaluations: owner-only lifecycle, items, reviews and the single-run report.

Thin HTTP layer over `RunService` (persistence, idempotency, review compare-and-set) and
`Engine` (pause, resume, cancel, retry and dispatch). Contract: docs/architecture/
evaluation/contracts.md and docs/architecture/contracts/openapi.yaml.

Status codes: 400 malformed body, field-level body error (bad verdict, over-long note,
too many or empty ids, unknown field) or non-integer parameter, 403 any non-owner
(checked before the Content-Type rule and the body, so a non-owner never gets a
400), 404 absent, deleted or another owner's run, 409 state conflict or
Idempotency-Key reuse, 412 stale If-Match, 422 invalid input (blank Idempotency-Key,
empty or unknown question ids, incompatible models, bad cursor), 503 index or
queue not ready, and 503 `busy` with `Retry-After` when the store exhausted its
commit attempts (nothing committed; retry the same request and key). 409, 412 and
422 use the `validation` error code, as for /api/settings. Messages are fixed text:
no question, answer, note or model text is echoed.
"""

from __future__ import annotations

import logging
import threading
from collections import Counter
from collections.abc import Callable
from types import SimpleNamespace
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, FastAPI, Request, Response
from fastapi.routing import APIRoute
from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

from archivist import preferences as prefs_mod
from archivist import scoring
from archivist.api import BODY_METHODS, ApiError, has_json_content_type, require_owner
from archivist.cloudtasks import CloudTasksQueue
from archivist.docstore import CommitExhausted, DocStore, FirestoreDocStore
from archivist.engine import Engine
from archivist.evaluation import EvaluationQuestion, QuestionBank
from archivist.judging import latest_automated
from archivist.runs import (
    ActiveRunExists,
    Attempt,
    IdempotencyConflict,
    IndexUnavailable,
    InvalidInput,
    NotFound,
    Review,
    RunError,
    RunService,
    StaleWrite,
    StateConflict,
    check_key,
)

log = logging.getLogger(__name__)

RunState = Literal[
    "queued",
    "running",
    "paused",
    "waiting_for_quota_reset",
    "completed",
    "completed_with_errors",
    "cancelled",
]
ItemStatus = Literal["pending", "complete", "failed", "unprocessed"]
ModelId = Annotated[str, StringConstraints(min_length=1, max_length=200)]
MAX_NOTE = 10_000
STORE_BUSY_RETRY_S = 5  # Retry-After for a store commit that was exhausted
MAX_QUESTIONS = 70
MAX_IF_MATCH_DIGITS = 18  # a review version is a small counter; bounds int()


class OwnerFirstRoute(APIRoute):
    """Run the owner check before FastAPI reads or parses the request body, so a
    non-owner never learns anything from a 400 on a malformed body."""

    def get_route_handler(self):
        handler = super().get_route_handler()

        async def owner_first(request: Request):
            require_owner(request)
            # the global guard defers this rule to here: owner check first
            if request.method in BODY_METHODS and not has_json_content_type(request):
                raise ApiError(
                    400, "validation", "Content-Type must be application/json."
                )
            return await handler(request)

        return owner_first


Owner = Annotated[str, Depends(require_owner)]  # runs before the body is parsed


# -- request bodies ----------------------------------------------------------------


class StartRequest(BaseModel):
    """More than 70 ids is a body-shape error (400, field `question_ids`); an empty,
    duplicate or unknown selection is a semantic 422 checked by the service."""

    model_config = ConfigDict(extra="forbid")

    bank_version: str
    question_ids: Annotated[list[str], Field(max_length=MAX_QUESTIONS)]
    answer_model: ModelId
    judge_model: ModelId


class ActionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    action: Literal["pause", "resume", "cancel", "retry"]
    item_ids: Annotated[list[str], Field(min_length=1, max_length=70)] | None = None

    @model_validator(mode="after")
    def _retry_only(self):
        if self.item_ids is not None and self.action != "retry":
            raise ValueError("item_ids apply to retry only")
        return self


class ReviewPatch(BaseModel):
    """Partial update. An omitted field is unchanged; `verdict: null` clears the
    override so the automated outcome applies again."""

    model_config = ConfigDict(extra="forbid")

    verdict: Literal["pass", "fail"] | None = None
    note: Annotated[str, Field(max_length=MAX_NOTE)] = ""


# -- responses ---------------------------------------------------------------------


class RunConfiguration(BaseModel):
    answer_model: str
    judge_model: str
    favorites: list[str]
    free_fallbacks: list[str]
    paid_opt_in: bool
    settings_version: int


class RunOut(BaseModel):
    id: str
    state: RunState
    created_at: str
    updated_at: str
    bank_version: str
    index_version: str
    question_ids: list[str]
    configuration: RunConfiguration
    completed: int
    pending: int
    resume_at: str | None
    error_code: str | None


class RunPage(BaseModel):
    runs: list[RunOut]
    next_cursor: str | None


class ItemSummary(BaseModel):
    question_id: str
    category: str
    stage: Literal["answer", "judge", "complete"]
    status: ItemStatus
    response_type: str | None
    actual_model: str | None
    automated: scoring.Automated | None
    score: float | None
    owner_verdict: scoring.Verdict | None
    final_verdict: scoring.Verdict | None
    error_kind: str | None
    critical_flags: list[str]


class TallyOut(BaseModel):
    selected: int
    passes: int
    fails: int
    pending: int
    pass_rate: float | None
    coverage: float | None
    average_score: float | None
    scored: int


class FallbackEvent(BaseModel):
    item_id: str
    reason: str
    model: str | None


class CriticalFailure(BaseModel):
    item_id: str
    flags: list[str]


class UsageTotals(BaseModel):
    attempts: int
    tokens: dict[str, float]
    cost: float
    cost_unknown_attempts: int


class ReportOut(BaseModel):
    overall: TallyOut
    by_category: dict[str, TallyOut]
    by_model: dict[str, TallyOut]
    response_types: dict[str, int]
    agreement_rate: float | None
    agreement_compared: int
    fallback_events: list[FallbackEvent]
    critical_failures: list[CriticalFailure]
    errors: dict[str, int]
    usage: UsageTotals


class RunDetail(BaseModel):
    run: RunOut
    items: list[ItemSummary]
    report: ReportOut


class ReviewOut(BaseModel):
    verdict: scoring.Verdict | None
    note: str
    version: int
    automated: scoring.Automated | None
    final_verdict: scoring.Verdict | None


class Evidence(BaseModel):
    index_version: str | None
    citations: list[str]
    retrieved: list[dict]


class ItemOut(BaseModel):
    run_id: str
    question_id: str
    question: EvaluationQuestion
    stage: Literal["answer", "judge", "complete"]
    status: ItemStatus
    error_kind: str | None
    attempts: list[Attempt]
    evidence: Evidence | None
    automated: scoring.ItemScore | None
    review: ReviewOut


# -- derivations (pure) ------------------------------------------------------------


def _latest(item: dict, stage: str, ok: bool = False) -> dict | None:
    for att in reversed(item["attempts"]):
        if att["stage"] == stage and not (ok and att.get("error_kind")):
            return att
    return None


def item_status(item: dict) -> tuple[ItemStatus, str | None]:
    """Execution state kept apart from the verdict: (status, latest error kind)."""
    if item.get("unprocessed"):
        return "unprocessed", None
    if item["stage"] == "complete":
        return "complete", None
    last = item["attempts"][-1] if item["attempts"] else None
    if item.get("parked") and last and last.get("error_kind"):
        return "failed", last["error_kind"]
    return "pending", None


def summarize(item: dict) -> ItemSummary:
    status, error_kind = item_status(item)
    answer = _latest(item, "answer", ok=True)
    auto = latest_automated(item)
    owner_verdict = (item.get("review") or {}).get("verdict")
    return ItemSummary(
        question_id=item["question_id"],
        category=item["question"]["category"],
        stage=item["stage"],
        status=status,
        response_type=answer.get("response_type") if answer else None,
        actual_model=answer.get("actual_model") if answer else None,
        automated=auto.outcome if auto else None,
        score=auto.score if auto else None,
        owner_verdict=owner_verdict,
        final_verdict=scoring.final_verdict(
            auto.outcome if auto else None, owner_verdict
        ),
        error_kind=error_kind,
        critical_flags=list(auto.critical_flags) if auto else [],
    )


def build_report(items: list[dict]) -> ReportOut:
    """Single-run report (scoring-v2) plus execution errors and usage, from saved facts
    only. Pending, failed and unprocessed items stay in coverage's denominator."""
    report_items, errors = [], Counter()
    attempts, cost, unknown = 0, 0.0, 0
    tokens: Counter = Counter()
    for item in items:
        s = summarize(item)
        answer = _latest(item, "answer", ok=True)
        report_items.append(
            scoring.ReportItem(
                id=s.question_id,
                category=s.category,
                model=s.actual_model,
                response_type=s.response_type,  # type: ignore[arg-type]
                automated=s.automated,
                score=s.score,
                critical_flags=tuple(s.critical_flags),
                owner_verdict=s.owner_verdict,
                fallback_reasons=tuple(answer["fallback_reasons"]) if answer else (),
            )
        )
        if s.error_kind:
            errors[s.error_kind] += 1
        for att in item["attempts"]:
            attempts += 1
            if att.get("cost") is None:
                unknown += 1
            else:
                cost += att["cost"]
            for key, value in (att.get("usage") or {}).items():
                tokens[key] += value
    rep = scoring.build_report(report_items)
    return ReportOut(
        overall=TallyOut(**rep.overall.model_dump()),
        by_category={k: TallyOut(**v.model_dump()) for k, v in rep.by_category.items()},
        by_model={k: TallyOut(**v.model_dump()) for k, v in rep.by_model.items()},
        response_types=rep.response_types,
        agreement_rate=rep.agreement_rate,
        agreement_compared=rep.agreement_compared,
        fallback_events=[
            FallbackEvent(item_id=i, reason=r, model=m)
            for i, r, m in rep.fallback_events
        ],
        critical_failures=[
            CriticalFailure(item_id=i, flags=list(f)) for i, f in rep.critical_failures
        ],
        errors=dict(errors),
        usage=UsageTotals(
            attempts=attempts,
            tokens=dict(tokens),
            cost=cost,
            cost_unknown_attempts=unknown,
        ),
    )


def review_out(item: dict) -> ReviewOut:
    review = Review.model_validate(item.get("review") or {})
    auto = latest_automated(item)
    outcome = auto.outcome if auto else None
    return ReviewOut(
        verdict=review.verdict,
        note=review.note,
        version=review.version,
        automated=outcome,
        final_verdict=scoring.final_verdict(outcome, review.verdict),
    )


def item_out(item: dict) -> ItemOut:
    status, error_kind = item_status(item)
    answer = _latest(item, "answer", ok=True)
    return ItemOut(
        run_id=item["run_id"],
        question_id=item["question_id"],
        question=EvaluationQuestion.model_validate(item["question"]),
        stage=item["stage"],
        status=status,
        error_kind=error_kind,
        attempts=[Attempt.model_validate(a) for a in item["attempts"]],
        evidence=Evidence(
            index_version=answer.get("index_version"),
            citations=answer["citations"],
            retrieved=answer["retrieved"],
        )
        if answer
        else None,
        automated=latest_automated(item),
        review=review_out(item),
    )


# -- wiring ------------------------------------------------------------------------


class _LazyQueue:
    """Cloud Tasks client built on first send from the worker variables. A missing
    variable fails the send; the run stays queued and reconciliation dispatches it."""

    def __init__(self, project: str | None):
        self._project, self._queue = project, None

    def enqueue(self, *args, **kwargs):
        if self._queue is None:
            import os

            env = os.environ
            need = (
                "TASKS_LOCATION",
                "TASKS_QUEUE",
                "WORKER_URL",
                "TASKS_SERVICE_ACCOUNT",
            )
            if not self._project or not all(env.get(n) for n in need):
                raise RuntimeError("task queue is not configured")
            self._queue = CloudTasksQueue(
                self._project,
                env["TASKS_LOCATION"],
                env["TASKS_QUEUE"],
                env["WORKER_URL"],
                env["TASKS_SERVICE_ACCOUNT"],
            )
        return self._queue.enqueue(*args, **kwargs)


def install(
    app: FastAPI,
    bank: QuestionBank,
    doc_store: DocStore | None,
    queue,
    current_index: Callable[[], str | None],
    project: str | None = None,
) -> RunService:
    router = APIRouter(route_class=OwnerFirstRoute)
    holder: dict = {"svc": None, "engines": {}}
    lock = threading.RLock()  # engine() builds the service under the same lock
    bank_ids = {q.id for q in bank.items}

    def service() -> RunService:
        with lock:
            if holder["svc"] is None:
                holder["svc"] = RunService(
                    doc_store or FirestoreDocStore(project), bank, current_index
                )
            return holder["svc"]

    def engine(owner: str) -> Engine:
        with lock:
            if owner not in holder["engines"]:
                holder["engines"][owner] = Engine(
                    service(), queue or _LazyQueue(project), owner
                )
            return holder["engines"][owner]

    def guard(fn):
        """Map service errors to the envelope; log only the exception type."""
        try:
            return fn()
        except ApiError:
            raise
        except IdempotencyConflict:
            raise ApiError(
                409, "validation", "Idempotency-Key was used with another request."
            ) from None
        except ActiveRunExists as e:
            raise ApiError(
                409, "validation", f"Another evaluation is active ({e})."
            ) from None
        except CommitExhausted:
            # nothing was committed: the same request (and key) can be retried
            log.warning("evaluation_store_busy")
            raise ApiError(
                503,
                "busy",
                "Evaluations are busy; retry shortly.",
                {"Retry-After": str(STORE_BUSY_RETRY_S)},
            ) from None
        except IndexUnavailable:
            raise ApiError(503, "not_ready", "The book index is not ready.") from None
        except StateConflict as e:
            raise ApiError(409, "validation", str(e).capitalize() + ".") from None
        except StaleWrite:
            raise ApiError(
                412, "validation", "Changed since loaded; reload and retry."
            ) from None
        except NotFound:
            raise ApiError(404, "not_found", "Not found.") from None
        except InvalidInput as e:
            raise ApiError(422, "validation", f"Invalid request: {e}.") from None
        except RunError as e:  # a subclass without a mapping: fail closed
            log.error("evaluation_error type=%s", type(e).__name__)
            raise ApiError(500, "internal", "Something went wrong.") from None
        except Exception as e:
            log.error("evaluation_store_error type=%s", type(e).__name__)
            raise ApiError(500, "internal", "Evaluations are unavailable.") from None

    def key_of(request: Request) -> str:
        try:
            return check_key(request.headers.get("idempotency-key"))
        except InvalidInput as e:
            raise ApiError(422, "validation", f"Invalid request: {e}.") from None

    def etag(version: int) -> str:
        return f'"{version}"'

    def run_out(view: dict) -> RunOut:
        return RunOut.model_validate(view)

    @router.post("/api/evaluations", status_code=202)
    def start_run(
        owner: Owner, body: StartRequest, request: Request, response: Response
    ) -> RunOut:
        key = key_of(request)
        policy = request.app.state.model_policy
        stored = policy.preferences(owner)
        # models and selection are the request's; fallbacks and favorites are the
        # owner's saved ones, which selection re-checks against the catalog per call
        candidate = prefs_mod.PreferencesUpdate.model_construct(
            answer_model=body.answer_model,
            judge_model=body.judge_model,
            favorites=[],
            free_fallbacks=[],
            paid_opt_in=stored.paid_opt_in,
            question_ids=body.question_ids,
        )
        # the settings rules for the chosen models and selection (availability, role
        # compatibility, paid opt-in, independence); no fallback or favorite checks
        problem = prefs_mod.validate(candidate, policy.snapshot(), bank_ids)
        if problem:
            raise ApiError(422, "validation", f"Invalid request: {problem}.")
        svc = service()

        def start() -> dict:
            try:
                return svc.start(
                    owner,
                    key,
                    body.bank_version,
                    body.question_ids,
                    body.answer_model,
                    body.judge_model,
                    stored,
                )
            except NotFound:  # replay of a key whose run was deleted
                raise ApiError(
                    404, "not_found", "The run for this Idempotency-Key was deleted."
                ) from None

        view = guard(start)
        guard(lambda: engine(owner).dispatch(view["id"]))
        response.headers["Location"] = f"/api/evaluations/{view['id']}"
        return run_out(view)

    @router.get("/api/evaluations")
    def list_runs(owner: Owner, limit: int = 20, cursor: str | None = None) -> RunPage:
        page = guard(lambda: service().list(owner, limit, cursor))
        return RunPage(
            runs=[run_out(r) for r in page["runs"]], next_cursor=page["next_cursor"]
        )

    @router.get("/api/evaluations/{run_id}")
    def run_detail(owner: Owner, run_id: str) -> RunDetail:

        view, items = guard(lambda: service().detail(owner, run_id))
        return RunDetail(
            run=run_out(view),
            items=[summarize(i) for i in items],
            report=build_report(items),
        )

    @router.get("/api/evaluations/{run_id}/items/{item_id}")
    def read_item(
        owner: Owner, run_id: str, item_id: str, response: Response
    ) -> ItemOut:
        out = item_out(guard(lambda: service().get_item(owner, run_id, item_id)))
        response.headers["ETag"] = etag(out.review.version)
        return out

    @router.post("/api/evaluations/{run_id}/actions", status_code=202)
    def run_action(
        owner: Owner, run_id: str, body: ActionRequest, request: Request
    ) -> RunOut:
        key = key_of(request)
        fingerprint = body.model_dump()

        def act() -> dict:
            svc = service()
            # claimed atomically first: of concurrent same-key requests one applies
            # the action and the others return the current run
            if svc.claim_action(owner, run_id, key, fingerprint):
                return svc.get(owner, run_id)
            eng = engine(owner)
            try:
                if body.action == "retry":
                    return eng.retry(run_id, body.item_ids)
                return getattr(eng, body.action)(run_id)
            except (RunError, CommitExhausted):
                # refused or exhausted before anything was committed (conflict,
                # invalid input, not found, store contention): the key can be
                # retried. Any other failure may have committed the action, so the
                # claim is kept: a replay returns the current run and the owner
                # retries with a new key.
                svc.release_action(owner, run_id, key)
                raise

        return run_out(guard(act))

    @router.patch("/api/evaluations/{run_id}/items/{item_id}/review")
    def patch_review(
        owner: Owner,
        run_id: str,
        item_id: str,
        body: ReviewPatch,
        request: Request,
        response: Response,
    ) -> ReviewOut:
        header = request.headers.get("if-match", "").strip()
        digits = header.strip('"')
        if (
            not header.startswith('"')
            or not digits.isascii()
            or not digits.isdigit()
            or len(digits) > MAX_IF_MATCH_DIGITS
        ):
            raise ApiError(
                422, "validation", "If-Match with the review ETag is required."
            )
        changes = {
            k: getattr(body, k)
            for k in body.model_fields_set
            if k in ("verdict", "note")
        }

        def edit() -> dict:
            svc = service()
            svc.review_item(owner, run_id, item_id, int(digits), changes)
            return svc.get_item(owner, run_id, item_id)

        out = review_out(guard(edit))
        response.headers["ETag"] = etag(out.version)
        return out

    @router.delete("/api/evaluations/{run_id}", status_code=204)
    def delete_run(owner: Owner, run_id: str) -> Response:
        svc = service()
        guard(lambda: svc.tombstone(owner, run_id))  # the run is gone for the owner
        try:  # the purge is asynchronous: a failure is left to reconciliation
            svc.purge(run_id)
        except Exception as e:
            log.error("purge_deferred type=%s", type(e).__name__)
        return Response(status_code=204)

    app.router.routes.extend(router.routes)  # plain routes, in registration order
    app.state.evaluations = SimpleNamespace(service=service, engine=engine)
