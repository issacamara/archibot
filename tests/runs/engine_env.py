"""Shared fixtures for the worker tests: fake queue, scripted provider, clocked env.

No network: the provider is a scripted transport, the store an in-memory document store,
the queue records tasks. Fixtures stand in for every model call (issue #96)."""

import html
import json
from datetime import UTC, datetime, timedelta

from archibot import judging, runs
from archibot.engine import RECONCILE_PATH, STAGE_PATH, Engine
from archibot.evaluation import load_bank
from archibot.models import ModelClient
from archibot.preferences import DEFAULT_ANSWER_MODEL, DEFAULT_JUDGE_MODEL, defaults
from archibot.quota import UsageCounters
from archibot.stages import Stages
from tests.fake_docstore import FakeDocStore
from tests.fakes import FakeStore
from tests.runs.test_judging import V1, make_index, snapshot, verdict
from tests.usage_fakes import FakeUsageStore

OWNER = "owner@example.com"
BANK = load_bank()
ALL = [q.id for q in BANK.items]
FB = "prime-intellect/intellect-4:free"
JUDGE = DEFAULT_JUDGE_MODEL
ANSWER_OK = {
    "status": "answered_full",
    "answer": "Alpha is right.",
    "chunk_ids": ["c1"],
}


class Crash(BaseException):
    """The process dies mid-call: nothing in the engine may handle it."""


class FakeQueue:
    def __init__(self):
        self.tasks: dict[str, dict] = {}
        self.fail = False
        self.delivered: set[str] = set()

    def enqueue(self, name, path, payload, schedule_time=None):
        if self.fail:
            raise OSError("queue down")
        self.tasks.setdefault(
            name, {"path": path, "payload": payload, "at": schedule_time}
        )

    def stage_names(self):
        return sorted(
            (n for n, t in self.tasks.items() if t["path"] == STAGE_PATH),
            key=lambda n: self.tasks[n]["payload"]["revision"],
        )

    def reconcile_names(self):
        return [n for n, t in self.tasks.items() if t["path"] == RECONCILE_PATH]


class Router:
    """Scripted provider: separate outcome lists for answers and judge calls; the last
    outcome repeats. An outcome is JSON (str or dict), an exception, or a callable."""

    def __init__(self):
        self.answer = [ANSWER_OK]
        self.judge = [None]  # None: a passing verdict for the item's category
        self.calls: list[tuple[str, str, str]] = []
        self.hook = None

    def generate(self, model, prompt, schema, timeout):
        kind = "judge" if "independent grader" in prompt else "answer"
        self.calls.append((kind, model, prompt))
        if self.hook:
            self.hook(kind, model)
        outs = self.answer if kind == "answer" else self.judge
        out = outs.pop(0) if len(outs) > 1 else outs[0]
        if callable(out):
            out = out()
        if out is None:
            out = verdict(_category(prompt))
        if isinstance(out, BaseException):
            raise out
        return out if isinstance(out, str) else json.dumps(out)

    def embed(self, model, texts, timeout, dims=None, task="document"):
        return [[1.0, 0.0] for _ in texts]

    def count(self, kind):
        return sum(1 for k, _, _ in self.calls if k == kind)


def _category(prompt):
    for q in BANK.items:
        if f"<question>{html.escape(q.question, quote=True)}</question>" in prompt:
            return q.category
    return "study"


class Env:
    def __init__(
        self, ids=("Q01", "Q02", "Q03"), limit=150, cfg=None, answer=None, docs=None,
        usage=None,
    ):  # fmt: skip
        self.t = datetime(2026, 12, 1, 10, 0, tzinfo=UTC)
        self.docs = docs if docs is not None else FakeDocStore()
        self.objects = FakeStore(make_index(V1, ["alpha passage", "beta passage"]))
        n = iter(range(10_000))
        self.svc = runs.RunService(
            self.docs, BANK, lambda: V1, self.now, lambda: f"run{next(n):03d}"
        )
        prefs = defaults(ALL).model_copy(update={"free_fallbacks": [FB]})
        if cfg:
            prefs = prefs.model_copy(update=cfg)
        # ids=None: no run yet (the integrated suite starts runs through the API)
        self.run = ids and self.svc.start(
            OWNER, "k", BANK.bank_version, list(ids),
            prefs.answer_model, prefs.judge_model, prefs,
        )  # fmt: skip
        self.rid = self.run["id"] if self.run else None
        self.transport = Router()
        if answer is not None:
            self.transport.answer = answer
        self.client = ModelClient(
            self.transport, "p", "f", "e", now=self.now, rand=lambda: 1.0
        )
        self.usage = usage or FakeUsageStore()
        self.counters = UsageCounters(self.usage, evaluation_limit=limit, now=self.now)
        self.snap = snapshot(DEFAULT_ANSWER_MODEL, JUDGE, FB)
        self.loader = judging.pinned_retriever_loader(self.objects)
        self.stages = Stages(self.client, lambda: self.snap, self.loader)
        self.queue = FakeQueue()
        tokens = iter(f"tok{i}" for i in range(10_000))
        self.engine = Engine(
            self.svc, self.queue, OWNER, self.stages, self.counters,
            now=self.now, new_token=lambda: next(tokens),
        )  # fmt: skip

    def now(self):
        return self.t

    def other(self, key="k2", ids=("Q05",)):
        """Try to start a second run for the same owner."""
        prefs = defaults(ALL).model_copy(update={"free_fallbacks": [FB]})
        return self.svc.start(
            OWNER, key, BANK.bank_version, list(ids),
            prefs.answer_model, prefs.judge_model, prefs,
        )  # fmt: skip

    def advance(self, **kw):
        self.t += timedelta(**kw)

    # -- delivery ----------------------------------------------------------------
    def due(self):
        return [
            n
            for n in self.queue.stage_names()
            if n not in self.queue.delivered
            and (
                self.queue.tasks[n]["at"] is None or self.queue.tasks[n]["at"] <= self.t
            )
        ]

    def deliver(self, name):
        p = self.queue.tasks[name]["payload"]
        out = self.engine.handle_stage(
            p["run_id"], p["item_id"], p["stage"], p["revision"]
        )
        if out == "ack":
            self.queue.delivered.add(name)
        return out

    def drain(self, limit=300):
        """Deliver due stage tasks like Cloud Tasks until none is due or one asks for a
        retry. Returns the outcomes in order."""
        outs = []
        for _ in range(limit):
            names = self.due()
            if not names:
                break
            out = self.deliver(names[0])
            outs.append(out)
            if out == "retry":
                break
        return outs

    def start_dispatch(self):
        assert self.engine.dispatch(self.rid)

    # -- reads -------------------------------------------------------------------
    def view(self):
        return self.svc.get(OWNER, self.rid)

    def item(self, qid="Q01"):
        return self.svc.get_item(OWNER, self.rid, qid)

    def raw(self):
        return self.docs.transact(lambda tx: tx.get(runs.RUNS, self.rid))

    def kinds(self, qid="Q01"):
        return [(a["stage"], a.get("error_kind")) for a in self.item(qid)["attempts"]]
