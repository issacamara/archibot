"""Private evaluation worker: Cloud Tasks deliveries for stages and reconciliation.

Run as a dedicated Cloud Run service from the same image:
`uvicorn --factory archivist.worker_app:create_app`. Only Cloud Tasks may call it: every
request needs an OIDC token issued to the queue's service account for this service's URL
(Cloud Run IAM enforces the same at the edge). Responses follow the queue contract:
204 acknowledges (done, duplicate, stale, paused or terminal work), 503 asks Cloud Tasks
to retry (transient infrastructure failure, a stage still leased, or an early wake).
Logs carry metadata only (ids and kinds), never questions, answers or passages.
"""

from __future__ import annotations

import logging
import os
import threading
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Literal

from fastapi import FastAPI, Request, Response
from fastapi.concurrency import run_in_threadpool
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from archivist import judging, quota
from archivist.catalog import Catalog, FirestoreCatalogStore
from archivist.cloudtasks import CloudTasksQueue
from archivist.docstore import FirestoreDocStore
from archivist.engine import RECONCILE_PATH, STAGE_PATH, Engine
from archivist.evaluation import load_bank
from archivist.index import GcsStore, current_version
from archivist.models import from_env
from archivist.runs import RunService
from archivist.stages import RetrieverCache, Stages

log = logging.getLogger("archivist.worker")
RETRY_AFTER_S = "30"


@dataclass(frozen=True)
class WorkerSettings:
    owner: str
    audience: str  # this service's URL; the OIDC token audience
    tasks_service_account: str
    project: str
    location: str
    queue: str
    bucket: str

    @classmethod
    def from_env(cls, env: Mapping[str, str] = os.environ) -> WorkerSettings:
        names = {
            "audience": "WORKER_URL",
            "tasks_service_account": "TASKS_SERVICE_ACCOUNT",
            "project": "GOOGLE_CLOUD_PROJECT",
            "location": "TASKS_LOCATION",
            "queue": "TASKS_QUEUE",
            "bucket": "CORPUS_BUCKET",
        }
        missing = [v for v in names.values() if not env.get(v)]
        # the single human owner, as for the API (service accounts are not owners)
        owners = {
            p.strip().lower()
            for p in env.get("ALLOWED_PRINCIPALS", "").split(",")
            if p.strip() and not p.strip().lower().endswith(".gserviceaccount.com")
        }
        if len(owners) != 1:
            missing.append("ALLOWED_PRINCIPALS")
        if missing:
            raise RuntimeError("missing worker configuration: " + ", ".join(missing))
        return cls(owner=next(iter(owners)), **{k: env[v] for k, v in names.items()})


class StageTask(BaseModel):
    model_config = ConfigDict(extra="forbid")

    run_id: str = Field(min_length=1, max_length=200)
    item_id: str = Field(min_length=1, max_length=200)
    stage: Literal["answer", "judge"]
    revision: int = Field(ge=1)


class Denied(Exception):
    def __init__(self, status: int):
        self.status = status


def google_oidc_verifier(audience: str, service_account: str) -> Callable[[str], bool]:
    """True only for a Google-signed token for this audience issued to the queue's
    service account with a verified email."""

    def verify(token: str) -> bool:
        from google.auth.transport import requests as grequests
        from google.oauth2 import id_token

        try:
            claims = id_token.verify_oauth2_token(
                token, grequests.Request(), audience=audience
            )
        except ValueError:
            return False
        return (
            claims.get("email_verified") is True
            and claims.get("email", "").lower() == service_account.lower()
        )

    return verify


def build_engine(s: WorkerSettings) -> Engine:
    """Real wiring; every client connects on first use."""
    store = GcsStore(s.bucket)
    svc = RunService(
        FirestoreDocStore(s.project), load_bank(), lambda: current_version(store)
    )
    catalog = Catalog(FirestoreCatalogStore(s.project))
    stages = Stages(
        from_env(),
        catalog.snapshot,
        RetrieverCache(judging.pinned_retriever_loader(store)),
    )
    settings_total = int(os.environ.get("ASK_DAILY_LIMIT", quota.DEFAULT_TOTAL_LIMIT))
    counters = quota.UsageCounters(
        quota.LazyFirestoreStore(s.project),
        total_limit=settings_total,
        evaluation_limit=min(
            int(
                os.environ.get("EVALUATION_DAILY_LIMIT", quota.DEFAULT_EVALUATION_LIMIT)
            ),
            settings_total,
        ),
    )
    queue = CloudTasksQueue(
        s.project, s.location, s.queue, s.audience, s.tasks_service_account
    )
    return Engine(svc, queue, s.owner, stages, counters)


def create_app(
    engine: Engine | None = None,
    verify: Callable[[str], bool] | None = None,
    settings: WorkerSettings | None = None,
) -> FastAPI:
    """Without arguments the app reads its environment on the first request, so it
    starts (and /health answers) even when a credential is missing."""
    holder: dict = {"engine": engine, "verify": verify}
    lock = threading.Lock()

    def verifier() -> Callable[[str], bool]:
        with lock:
            if holder["verify"] is None:
                s = settings or WorkerSettings.from_env()
                holder["verify"] = google_oidc_verifier(
                    s.audience, s.tasks_service_account
                )
            return holder["verify"]

    def get_engine() -> Engine:
        with lock:
            if holder["engine"] is None:
                holder["engine"] = build_engine(settings or WorkerSettings.from_env())
            return holder["engine"]

    app = FastAPI(
        title="Archibot evaluation worker",
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
    )

    def authenticate(request: Request) -> Engine:
        # the token is verified before any engine or client is built: an unauthenticated
        # or wrong caller gets 401/403 even when the worker is misconfigured or has no
        # credentials, and never triggers a build
        scheme, _, token = request.headers.get("authorization", "").partition(" ")
        if scheme.lower() != "bearer" or not token:
            raise Denied(401)
        try:
            verify_token = verifier()
        except RuntimeError:
            # unconfigured worker: it cannot verify anyone, so nobody is authenticated
            raise Denied(401) from None
        try:
            ok = verify_token(token)
        except Exception as e:  # e.g. a Google transport error: fail closed, retryable
            log.error("verify_error type=%s", type(e).__name__)
            raise Denied(503) from None
        if not ok:
            raise Denied(403)
        return get_engine()

    @app.exception_handler(Denied)
    async def _denied(_: Request, exc: Denied):
        return JSONResponse({"error": "forbidden"}, status_code=exc.status)

    @app.exception_handler(RequestValidationError)
    async def _invalid(_: Request, exc: RequestValidationError):
        return JSONResponse({"error": "validation"}, status_code=422)

    def unavailable() -> Response:
        return Response(status_code=503, headers={"Retry-After": RETRY_AFTER_S})

    @app.get("/health", include_in_schema=False)
    def health():
        return {"status": "ok"}

    @app.post(STAGE_PATH)
    async def stage(request: Request):
        # authentication first, so an unauthenticated caller never learns about body
        # validation (401/403, not 422); the body is parsed only for a verified caller
        eng = await run_in_threadpool(authenticate, request)
        try:
            task = StageTask.model_validate_json(await request.body())
        except ValidationError:
            return JSONResponse({"error": "validation"}, status_code=422)
        try:
            # blocking engine work runs off the event loop, so /health and other
            # requests stay responsive during a long stage
            outcome = await run_in_threadpool(
                eng.handle_stage, task.run_id, task.item_id, task.stage, task.revision
            )
        except Exception as e:  # never printed beyond its type
            log.error("stage_error type=%s", type(e).__name__)
            return unavailable()
        return Response(status_code=204) if outcome == "ack" else unavailable()

    @app.post(RECONCILE_PATH)
    def reconcile(request: Request):
        eng = authenticate(request)
        try:
            eng.reconcile()
        except Exception as e:
            log.error("reconcile_error type=%s", type(e).__name__)
            return unavailable()
        return Response(status_code=204)

    return app
