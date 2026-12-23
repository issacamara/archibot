"""The two evaluation stages the worker runs: answer and judge (evaluation v2).

Answer uses the normal pipeline (`answer.ask`) against the run's pinned index, with the
rubric absent from the request, and saves the response, citations, ordered retrieved ids
with scores and the requested and actual models. Judge delegates to
`judging.judge_item`.
Both reserve a shared evaluation counter slot for every external attempt (the engine's
guarded counters), and a recorded failure (`missing_index`, `no_eligible_model`,
`retrieval_failed`, `generation_failed`, `generation_rejected`, `no_independent_judge`,
`judge_failed`, `missing_passage`) parks the item as pending for an explicit retry while
later items continue. QuotaExhausted, ProviderQuota, Interrupted and, while the run has
rate waits left, RateLimited propagate to the engine, which saves progress and resumes
the same stage; nothing is recorded for them.
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable

from pydantic import BaseModel

from archibot import answer, judging, routed
from archibot.catalog import Snapshot
from archibot.engine import Interrupted
from archibot.index import Retriever
from archibot.models import Busy, Generated, ModelClient, Rejected
from archibot.preferences import Preferences
from archibot.quota import UsageCounters
from archibot.runs import Attempt, Retrieved, StaleWrite
from archibot.selection import NoEligibleModel
from archibot.selection import plan as select_plan

log = logging.getLogger(__name__)

ANSWER_TIMEOUT_S = 60.0
ANSWER_DEADLINE_S = 300.0  # all attempts of one answer; below the lease lifetime
RATE_WAITS_MAX = 4  # consecutive waits on a short rate limit before items are parked
REFUSALS = ("out_of_scope", "no_passage")


class _EvalClient:
    """A `ModelClient` stand-in for `answer.ask`: embedding is unchanged (it stays tied
    to the index); generation follows the plan and reserves a slot for every attempt."""

    def __init__(
        self,
        client: ModelClient,
        counters: UsageCounters,
        plan,
        requested: str,
        outcome: dict,
    ):
        self._client, self._counters, self._plan = client, counters, plan
        self._requested, self._outcome = requested, outcome

    def embed(self, *args, **kwargs):
        return self._client.embed(*args, **kwargs)

    def generate(self, prompt: str, schema: type[BaseModel], remaining=None):
        self._outcome["generating"] = True
        r = routed.generate(
            self._client.transport,
            self._counters,
            self._plan,
            prompt,
            schema,
            scope="evaluation",
            requested=self._requested,
            timeout=ANSWER_TIMEOUT_S,
            remaining=remaining,
        )
        self._outcome["routed"] = r
        return Generated(r.actual_model, r.data)  # type: ignore[arg-type]


def _may_wait(run: dict, stage: str) -> bool:
    return run.get("rate_waits", {}).get(stage, 0) < RATE_WAITS_MAX


def _response_text(result: dict) -> str:
    status = result["status"]
    if status == "clarify":
        return result.get("clarification_question", "")
    if status in REFUSALS:
        return f"[{status}]"
    parts = [result.get("answer", "")]
    for label, key in (
        ("Supported by the book", "supported"),
        ("Left open by the book", "open"),
        ("Not from the book", "not_from_book"),
    ):
        if result.get(key):
            parts.append(f"{label}: {result[key]}")
    return "\n\n".join(p for p in parts if p)


class RetrieverCache:
    """Loads exact index versions from the store and keeps the most recent few."""

    def __init__(self, load: Callable[[str], Retriever | None], keep: int = 2):
        self._load, self._keep = load, keep
        self._cache: dict[str, Retriever] = {}
        self._lock = threading.Lock()

    def __call__(self, version: str) -> Retriever | None:
        with self._lock:
            if version in self._cache:
                return self._cache[version]
        retriever = self._load(version)
        if retriever is not None:
            with self._lock:
                while len(self._cache) >= self._keep:
                    self._cache.pop(next(iter(self._cache)))
                self._cache[version] = retriever
        return retriever


class Stages:
    def __init__(
        self,
        client: ModelClient,
        snapshot: Callable[[], Snapshot],
        load_retriever: Callable[[str], Retriever | None],
        tuning: answer.Tuning | None = None,
    ):
        self._client, self._snapshot = client, snapshot
        self._load = load_retriever
        self._tuning = tuning or answer.Tuning()

    def run(self, stage, svc, owner, run, item, counters) -> dict | None:
        if stage == "judge":
            out = judging.judge_item(
                svc,
                owner,
                run["id"],
                item["question_id"],
                transport=self._client.transport,
                counters=counters,
                snapshot=self._snapshot(),
                load_retriever=self._load,
                wait_on_rate=_may_wait(run, stage),
            )
            if out["status"] == "skipped":
                if out["reason"] == "complete":
                    raise StaleWrite("already judged")
                raise Interrupted(out["reason"])
            return out
        return self._answer(svc, owner, run, item, counters)

    def _fail(self, svc, owner, run, item, kind: str, reasons=None) -> dict:
        requested = run["configuration"]["answer_model"]
        saved = svc.record_attempt(
            owner,
            run["id"],
            item["question_id"],
            Attempt(
                stage="answer",
                index_version=run["index_version"],
                requested_model=requested,
                error_kind=kind,
                fallback_reasons=reasons or [],
            ),
            item["revision"],
            "answer",
        )
        log.info(
            "answer_failed run=%s item=%s kind=%s", run["id"], item["question_id"], kind
        )
        return {"status": "failed", "reason": kind, "item": saved}

    def _answer(self, svc, owner, run, item, counters) -> dict:
        question, cfg = item["question"], run["configuration"]
        requested = cfg["answer_model"]
        retriever = self._load(run["index_version"])
        if retriever is None or retriever.version != run["index_version"]:
            return self._fail(svc, owner, run, item, "missing_index")
        prefs = Preferences(
            answer_model=requested,
            judge_model=cfg["judge_model"],
            favorites=cfg["favorites"],
            free_fallbacks=cfg["free_fallbacks"],
            paid_opt_in=cfg["paid_opt_in"],
            question_ids=[item["question_id"]],
            version=cfg["settings_version"],
        )
        try:
            plan = select_plan("answer", self._snapshot(), prefs, requested)
        except NoEligibleModel as e:
            return self._fail(
                svc,
                owner,
                run,
                item,
                "no_eligible_model",
                [f"{m}:{r}" for m, r in sorted(e.skipped.items())],
            )
        outcome: dict = {}
        trace: dict = {}
        client = _EvalClient(self._client, counters, plan, requested, outcome)
        mode = question["mode"]
        try:
            result = answer.ask(
                client,  # type: ignore[arg-type]
                retriever,
                mode=mode,
                form="explanation" if mode == "study" else None,
                question=question["question"],
                tuning=self._tuning,
                deadline_s=ANSWER_DEADLINE_S,
                trace=trace,
            )
        except routed.AllModelsFailed as e:
            if isinstance(e, routed.RateLimited) and _may_wait(run, "answer"):
                raise
            return self._fail(
                svc,
                owner,
                run,
                item,
                "generation_failed",
                [f"{m}:{k}" for m, k in e.failures.items()],
            )
        except (Busy, Rejected) as e:
            kind = (
                (
                    "generation_rejected"
                    if isinstance(e, Rejected)
                    else "generation_failed"
                )
                if outcome.get("generating")
                else "retrieval_failed"
            )
            return self._fail(svc, owner, run, item, kind)
        r = outcome.get("routed")
        status = result["status"]
        saved = svc.record_attempt(
            owner,
            run["id"],
            item["question_id"],
            Attempt(
                stage="answer",
                response_type=(
                    "clarification"
                    if status == "clarify"
                    else "refusal"
                    if status in REFUSALS
                    else "answer"
                ),
                text=_response_text(result),
                citations=[cid for c in result["citations"] for cid in c["chunk_ids"]],
                retrieved=[
                    Retrieved(passage_id=pid, score=score)
                    for pid, score in trace.get("retrieved", [])
                ],
                index_version=run["index_version"],
                requested_model=requested,
                actual_model=r.actual_model if r else None,
                fallback_reasons=[r.fallback_reason] if r and r.fallback_reason else [],
            ),
            item["revision"],
            "judge",
        )
        return {"status": "answered", "reason": None, "item": saved}
