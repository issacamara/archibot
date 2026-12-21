"""Integrated evaluation workflow harness (issue #102).

One stack for the whole feature. The real owner API app and the real private worker
app share one document store, one usage store, one task queue, one index store and
one clock. The owner starts and controls runs over HTTP, and every task the API
enqueues is delivered to the worker over HTTP like Cloud Tasks would. Only the model
transport (scripted, no network) and the queue (an in-memory recorder) are fake. The
stores are the in-memory fakes or, with `backend="emulator"`, the real Firestore
document and usage stores on the Firestore emulator in an isolated project.

Time is fake and explicit: `stack.advance(...)` moves the worker, the usage counters
and Ask together, so UTC-midnight behavior is exercised without sleeping.
"""

import json
import os
import socket
from datetime import timedelta
from uuid import uuid4

from fastapi.testclient import TestClient

from archivist import judging, runs
from archivist.api import Settings, create_app
from archivist.catalog import Catalog
from archivist.docstore import FirestoreDocStore
from archivist.engine import RECONCILE_PATH, STAGE_PATH, Engine
from archivist.index import IndexState
from archivist.models import ModelClient, OpenRouterTransport
from archivist.preferences import DEFAULT_ANSWER_MODEL, DEFAULT_JUDGE_MODEL
from archivist.quota import FirestoreUsageStore, UsageCounters
from archivist.stages import Stages
from archivist.worker_app import create_app as create_worker_app
from tests.answer.test_ask import passages
from tests.fake_docstore import FakeDocStore
from tests.fakes import FakeCatalogStore, FakePreferenceStore, FakeStore
from tests.runs.engine_env import ALL, BANK, OWNER, FakeQueue, Router
from tests.runs.test_judging import V1, make_index
from tests.test_model_catalog import listing
from tests.usage_fakes import FakeUsageStore

OTHER = "other@example.com"
QUEUE_TOKEN = {"authorization": "Bearer queue-token"}
EMULATOR = os.environ.get("FIRESTORE_EMULATOR_HOST", "")


def emulator_up() -> bool:
    try:
        host, port = EMULATOR.rsplit(":", 1)
        socket.create_connection((host, int(port)), timeout=0.5).close()
        return True
    except (ValueError, OSError):
        return False


def headers(who=OWNER):
    return {"X-Goog-Authenticated-User-Email": f"accounts.google.com:{who}"}


class AskTransport(OpenRouterTransport):
    """Ask answers for any model; counted by the shared interactive counter."""

    def __init__(self):
        super().__init__("key")
        self.asks = 0

    def generate(self, model, prompt, schema, timeout):
        self.asks += 1
        return json.dumps(
            {"status": "answered_full", "answer": "ask ok", "chunk_ids": ["c1"]}
        )

    def embed(self, model, texts, timeout, dims=None, task="document"):
        return [[1.0, 0.0, 0.0, 0.0] for _ in texts]


class Stack:
    def __init__(
        self,
        backend="fake",
        *,
        total=200,
        evaluation=150,
        allowed=(OWNER,),
        catalog_payload=None,
    ):
        from datetime import UTC, datetime

        self.project = f"wf-{uuid4().hex[:12]}"
        self.backend = backend
        self.t = datetime(2026, 12, 1, 10, 0, tzinfo=UTC)
        self.current = V1
        self.docs = (
            FirestoreDocStore(self.project) if backend == "emulator" else FakeDocStore()
        )
        self.usage = (
            FirestoreUsageStore(self.project)
            if backend == "emulator"
            else FakeUsageStore()
        )
        self.objects = FakeStore(make_index(V1, ["alpha passage", "beta passage"]))
        self.queue = FakeQueue()
        self.transport = Router()
        self.ask = AskTransport()
        self.catalog = Catalog(
            FakeCatalogStore(),
            lambda url, timeout: catalog_payload or listing(),
            self.now,
        )
        self.preferences = FakePreferenceStore()
        self.counters = UsageCounters(
            self.usage, total_limit=total, evaluation_limit=evaluation, now=self.now
        )
        client = ModelClient(
            self.transport, "p", "f", "e", now=self.now, rand=lambda: 1.0
        )
        self.bank_svc = runs.RunService(self.docs, BANK, lambda: self.current, self.now)
        tokens = iter(f"tok{i}" for i in range(100_000))
        self.engine = Engine(
            self.bank_svc,
            self.queue,
            OWNER,
            Stages(
                client,
                self.catalog.snapshot,
                judging.pinned_retriever_loader(self.objects),
            ),
            self.counters,
            now=self.now,
            new_token=lambda: next(tokens),
        )
        self._total, self._evaluation = total, evaluation
        app = self.make_app(allowed)
        self.app = app
        self.api = TestClient(app, raise_server_exceptions=False, headers=headers())
        self.worker = TestClient(
            create_worker_app(self.engine, lambda t: t == "queue-token"),
            raise_server_exceptions=False,
        )
        self.delivered: set[str] = set()
        self.key = 0

    def make_app(self, allowed):
        """An owner API app over this stack's stores for the given principal (the
        production API serves exactly one human owner)."""
        app = create_app(
            Settings(
                frozenset(allowed),
                ask_daily_limit=self._total,
                evaluation_daily_limit=self._evaluation,
            ),
            model_client=ModelClient(
                self.ask, "p", "f", "embed-model", now=self.now, rand=lambda: 1.0
            ),
            catalog=self.catalog,
            preference_store=self.preferences,
            usage_store=self.usage,
            doc_store=self.docs,
            task_queue=self.queue,
            current_index=lambda: self.current,
        )
        app.state.index = IndexState("loaded", "ok", passages())
        app.state.usage.now = self.now  # Ask and the worker share one clock
        return app

    def client_for(self, who):
        """A signed-in client of another owner's API app on the same stores."""
        return TestClient(
            self.make_app((who,)), raise_server_exceptions=False, headers=headers(who)
        )

    def now(self):
        return self.t

    def advance(self, **kw):
        self.t += timedelta(**kw)

    # -- owner API ---------------------------------------------------------------
    def idem(self):
        self.key += 1
        return {"Idempotency-Key": f"key-{self.key}"}

    def start(self, ids=None, **over):
        body = {
            "bank_version": BANK.bank_version,
            "question_ids": list(ids or ALL),
            "answer_model": DEFAULT_ANSWER_MODEL,
            "judge_model": DEFAULT_JUDGE_MODEL,
            **over,
        }
        return self.api.post("/api/evaluations", headers=self.idem(), json=body)

    def begin(self, ids=None, **over):
        r = self.start(ids, **over)
        assert r.status_code == 202, r.text
        return r.json()["id"]

    def detail(self, rid, client=None):
        r = (client or self.api).get(f"/api/evaluations/{rid}")
        assert r.status_code == 200, r.text
        return r.json()

    def state(self, rid):
        return self.detail(rid)["run"]["state"]

    def action(self, rid, name, key=None, **extra):
        return self.api.post(
            f"/api/evaluations/{rid}/actions",
            headers={"Idempotency-Key": key or self.idem()["Idempotency-Key"]},
            json={"action": name, **extra},
        )

    def item(self, rid, qid):
        r = self.api.get(f"/api/evaluations/{rid}/items/{qid}")
        assert r.status_code == 200, r.text
        return r

    def ask_question(self):
        return self.api.post(
            "/api/ask",
            json={"mode": "study", "form": "explanation", "question": "q"},
        )

    # -- worker (the queue's side) -------------------------------------------------
    def due(self):
        return [
            n
            for n in self.queue.stage_names()
            if n not in self.delivered
            and (
                self.queue.tasks[n]["at"] is None or self.queue.tasks[n]["at"] <= self.t
            )
        ]

    def deliver(self, name, token=QUEUE_TOKEN):
        payload = self.queue.tasks[name]["payload"]
        r = self.worker.post(STAGE_PATH, json=payload, headers=token)
        if r.status_code == 204:
            self.delivered.add(name)
        return r.status_code

    def pump(self, limit=1000):
        """Deliver due tasks in revision order like Cloud Tasks (one at a time); stop at
        the first retry request. Returns the status codes in order."""
        codes = []
        for _ in range(limit):
            names = self.due()
            if not names:
                break
            codes.append(self.deliver(names[0]))
            if codes[-1] != 204:
                break
        return codes

    def reconcile(self):
        return self.worker.post(RECONCILE_PATH, headers=QUEUE_TOKEN).status_code

    # -- storage checks ----------------------------------------------------------------
    def calls(self, kind):
        return self.transport.count(kind)


class Injection:
    """Calls the scenario made fail (`models`); `stop()` lets later calls through."""

    def __init__(self, times):
        self.left, self.models = times, []

    def stop(self):
        self.left = 0


def inject(stack, qid, kind, outcome, times=1):
    """Make the next `times` provider calls of `kind` ("answer" or "judge") for question
    `qid` raise `outcome` (or return it), found by the question text in the prompt, so
    the scenario does not depend on call order."""
    import html

    text = html.escape(next(q.question for q in BANK.items if q.id == qid), quote=True)
    real, hook = stack.transport.generate, Injection(times)

    def generate(model, prompt, schema, timeout):
        is_judge = "independent grader" in prompt
        if (
            hook.left > 0
            and (kind == "judge") == is_judge
            and f"<question>{text}</question>" in prompt
        ):
            hook.left -= 1
            hook.models.append(model)
            if isinstance(outcome, BaseException):
                raise outcome
            return outcome if isinstance(outcome, str) else json.dumps(outcome)
        return real(model, prompt, schema, timeout)

    stack.transport.generate = generate
    return hook
