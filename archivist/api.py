"""archivist.api: app factory, IAP check, JSON/Origin guard, limits, cap, logs.

Routes are added by later issues; they use the models and `enforce_ask_cap` from here.
"""

import asyncio
import json
import logging
import os
import threading
import time
from collections.abc import Mapping
from contextlib import asynccontextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Annotated, Literal
from urllib.parse import urlsplit

from fastapi import Depends, FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    field_validator,
    model_validator,
)
from starlette.exceptions import HTTPException as StarletteHTTPException

from archivist import answer, quota, routed, selection
from archivist.evaluation import QuestionBank, load_bank
from archivist.index import GcsStore, IndexState, Store, load_state
from archivist.models import (
    EMBEDDING_DIMS,
    Busy,
    ConfigError,
    ModelClient,
    OpenRouterTransport,
    from_env,
)

log = logging.getLogger("archivist.api")
IDENTITY_HEADER = "X-Goog-Authenticated-User-Email"
ERROR_CODES = (
    "validation",
    "unauthorized",
    "forbidden",
    "not_found",
    "daily_limit",
    "busy",
    "not_ready",
    "internal",
)
MUTATING = {"POST", "PUT", "PATCH", "DELETE"}
BODY_METHODS = {"POST", "PUT", "PATCH"}
# SAD T4: the Vite build has no inline script, so no 'unsafe-inline' is needed.
SECURITY_HEADERS = {
    "Content-Security-Policy": "default-src 'self'; frame-ancestors 'none'",
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
}
CLIENT_ROUTES = (
    "/",
    "/saved",
    "/settings",
    "/evaluations",
    "/evaluations/new",
    "/evaluations/{run_id}",
    "/evaluations/{run_id}/items/{item_id}",
)


# SAD request limits (UX-004, UX-016): trim, then non-blank and within the max.
def _text(max_length: int):
    return Annotated[
        str,
        StringConstraints(strip_whitespace=True, min_length=1, max_length=max_length),
    ]


Question = _text(2000)
Reply = _text(1000)
Answer = _text(20000)


class _NoNull(BaseModel):
    """Optional fields may be omitted but never null (non-nullable in contract)."""

    model_config = ConfigDict(extra="forbid")

    @field_validator("*", mode="before")
    @classmethod
    def _reject_null(cls, v):
        if v is None:
            raise ValueError("null is not allowed")
        return v


class Clarification(BaseModel):
    model_config = ConfigDict(extra="forbid")
    question: Annotated[str, Field(max_length=1000)]
    reply: Reply


class AskRequest(_NoNull):
    mode: Literal["study", "scenario"]
    form: Literal["explanation", "example", "reference"] = None  # type: ignore[assignment]
    question: Question
    clarification: Clarification = None  # type: ignore[assignment]
    answer_model: Annotated[str, StringConstraints(min_length=1, max_length=200)] = None  # type: ignore[assignment]


class EntryCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    question: Question
    answer: Answer
    citation_ids: Annotated[list[str], Field(min_length=1)]


class EntryUpdate(_NoNull):
    question: Question = None  # type: ignore[assignment]
    answer: Answer = None  # type: ignore[assignment]

    @model_validator(mode="after")
    def _one_field(self):
        if not self.model_fields_set:
            raise ValueError("at least one of question or answer is required")
        return self


@dataclass(frozen=True)
class Settings:
    allowed_principals: frozenset[str]
    ask_daily_limit: int = quota.DEFAULT_TOTAL_LIMIT  # shared Ask + worker calls
    evaluation_daily_limit: int = quota.DEFAULT_EVALUATION_LIMIT

    @classmethod
    def from_env(cls, env: Mapping[str, str] = os.environ) -> "Settings":
        raw = env.get("ALLOWED_PRINCIPALS", "")
        principals = frozenset(p.strip().lower() for p in raw.split(",") if p.strip())
        return cls(
            principals,
            int(env.get("ASK_DAILY_LIMIT", str(quota.DEFAULT_TOTAL_LIMIT))),
            int(env.get("EVALUATION_DAILY_LIMIT", str(quota.DEFAULT_EVALUATION_LIMIT))),
        )


class ApiError(Exception):
    def __init__(
        self,
        status: int,
        error: str,
        message: str,
        headers: dict[str, str] | None = None,
    ):
        self.status, self.error, self.message = status, error, message
        self.headers = headers or {}


def _envelope(status: int, error: str, message: str) -> JSONResponse:
    return JSONResponse({"error": error, "message": message}, status_code=status)


def _limit_error(exc: quota.QuotaExhausted) -> ApiError:
    wait = max(1, int((exc.resets_at - quota.utc_now()).total_seconds()))
    return ApiError(
        429,
        "daily_limit",
        "Daily question limit reached. Try again tomorrow (UTC).",
        {"Retry-After": str(wait)},
    )


def enforce_ask_cap(request: Request) -> None:
    """Dependency for POST /api/ask; reserves one shared interactive call (the first
    model attempt) for every request reaching the route, in a Firestore transaction."""
    try:
        request.app.state.usage.reserve("interactive")
    except quota.QuotaExhausted as exc:
        raise _limit_error(exc) from None
    except Exception as exc:  # fail closed; the cause is never printed
        log.error("usage_counter_error type=%s", type(exc).__name__)
        raise ApiError(500, "internal", "Something went wrong.") from None


def _principal(request: Request) -> str:
    # IAP sends "accounts.google.com:<email>".
    return request.headers.get(IDENTITY_HEADER, "").rsplit(":", 1)[-1].strip().lower()


def require_owner(request: Request) -> str:
    """The single human owner's principal; deployment service accounts are refused.
    Terraform allows one human and a deployment service account through IAP."""
    owners = {
        email
        for email in request.app.state.settings.allowed_principals
        if not email.endswith(".gserviceaccount.com")
    }
    principal = _principal(request)
    if owners != {principal}:
        raise ApiError(403, "forbidden", "Only the owner can access evaluations.")
    return principal


def _guard(request: Request, settings: Settings) -> JSONResponse | None:
    if not request.url.path.startswith("/api"):  # /health and the static app are exempt
        return None
    principal = _principal(request)
    if not principal or principal not in settings.allowed_principals:
        return _envelope(
            403, "forbidden", "This account is not allowed to use Archibot."
        )
    if request.method in MUTATING:
        origin = request.headers.get("origin")
        if origin and urlsplit(origin).netloc != request.headers.get("host", ""):
            return _envelope(403, "forbidden", "Cross-origin requests are not allowed.")
        # /api/evaluations* enforces the same rule in its owner-first route, after
        # the owner check, so a non-owner gets 403 and never a 400.
        if (
            request.method in BODY_METHODS
            and not _owner_first_path(request.url.path)
            and not has_json_content_type(request)
        ):
            return _envelope(
                400, "validation", "Content-Type must be application/json."
            )
    return None


def has_json_content_type(request: Request) -> bool:
    return (
        request.headers.get("content-type", "").split(";")[0].strip().lower()
        == "application/json"
    )


def _owner_first_path(path: str) -> bool:
    return path == "/api/evaluations" or path.startswith("/api/evaluations/")


def _model_client(app: FastAPI) -> ModelClient:
    """One client per process, built under a lock; ConfigError is logged once."""
    with app.state.client_lock:
        if app.state.model_client is None:
            try:
                app.state.model_client = from_env()
            except ConfigError as e:  # names of variables only, never values
                if not app.state.client_error_logged:
                    app.state.client_error_logged = True
                    log.error("model_client_config %s", e)
                raise
        return app.state.model_client


def _selected_client(
    request: Request, client: ModelClient, requested: str, outcome: dict
):
    """Owner-selected answer model: free-only fallback plan, counted attempts."""
    owner = require_owner(request)
    policy = getattr(request.app.state, "model_policy", None)
    if policy is None or not isinstance(client.transport, OpenRouterTransport):
        raise ApiError(422, "validation", "Invalid request: answer_model")
    try:
        chosen = selection.plan(
            "answer", policy.snapshot(), policy.preferences(owner), requested
        )
    except selection.NoEligibleModel:
        raise ApiError(422, "validation", "Invalid request: answer_model") from None
    return routed.routed_client(
        client, request.app.state.usage, chosen, requested, "interactive", outcome
    )


def _report_models(result: dict, requested: str, r: routed.Routed | None) -> None:
    """Replace the legacy role with requested and actual model ids and any reason."""
    result.pop("model", None)
    result["requested_model"] = requested
    if r is not None:
        result["actual_model"] = r.actual_model
        if r.fallback_reason:
            result["fallback_reason"] = r.fallback_reason


def _configure_logging() -> None:
    """INFO for archivist.* only (uvicorn --factory leaves the root logger at WARNING);
    other libraries stay quiet. Idempotent. Lines carry metadata, never text."""
    pkg = logging.getLogger("archivist")
    pkg.setLevel(logging.INFO)
    if not pkg.handlers:
        h = logging.StreamHandler()
        h.setFormatter(logging.Formatter("%(levelname)s %(name)s %(message)s"))
        pkg.addHandler(h)


def create_app(
    settings: Settings | None = None,
    static_dir: Path | None = None,
    store: Store | None = None,
    embedding_model: str | None = None,
    embedding_dims: int = EMBEDDING_DIMS,
    build: str | None = None,
    entry_store=None,
    model_client: ModelClient | None = None,
    catalog=None,
    preference_store=None,
    usage_store: quota.UsageStore | None = None,
    doc_store=None,
    task_queue=None,
    current_index=None,
) -> FastAPI:
    """`store` defaults to the CORPUS_BUCKET GCS bucket; the index loads once at
    startup (lifespan, off the event loop) and is never reloaded: a new index takes
    effect when a new revision starts (SAD: disposability, INDEX_REFRESH)."""
    _configure_logging()
    settings = settings or Settings.from_env()
    static_dir = static_dir or Path(os.environ.get("STATIC_DIR", "web/dist"))
    embedding_model = embedding_model or os.environ.get("EMBEDDING_MODEL_ID", "")
    build = build or os.environ.get("BUILD_SHA", "unknown")

    def make_store() -> Store:
        return store or GcsStore(os.environ["CORPUS_BUCKET"])

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        app.state.index = await asyncio.to_thread(
            load_state, make_store, embedding_model, embedding_dims
        )
        yield

    app = FastAPI(
        lifespan=lifespan,
        title="Archibot API",
        version="1.0.0",
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
    )
    app.state.settings = settings
    app.state.usage = quota.UsageCounters(
        usage_store or quota.LazyFirestoreStore(os.environ.get("GOOGLE_CLOUD_PROJECT")),
        total_limit=settings.ask_daily_limit,
        evaluation_limit=min(settings.evaluation_daily_limit, settings.ask_daily_limit),
    )
    # app.state.index.retriever.top_k(query_vector, k) serves the ask service.
    app.state.index = IndexState()
    app.state.model_client = model_client  # None: built from env on the first ask
    app.state.client_lock = threading.Lock()
    app.state.client_error_logged = False
    # invalid ASK_MIN_SCORE / ASK_TOP_K raise ConfigError here, at startup
    app.state.tuning = answer.Tuning.from_env()
    log.info(
        "ask_tuning min_score=%s top_k=%d",
        app.state.tuning.min_score,
        app.state.tuning.top_k,
    )

    from archivist.entries import install  # late: entries imports this module

    install(app, entry_store, os.environ.get("GOOGLE_CLOUD_PROJECT"))

    bank = load_bank()

    @app.get("/api/evaluation/questions", response_model_exclude_none=True)
    def evaluation_questions(request: Request) -> QuestionBank:
        require_owner(request)
        return bank

    from archivist.model_routes import install as install_model_routes

    install_model_routes(
        app, bank, catalog, preference_store, os.environ.get("GOOGLE_CLOUD_PROJECT")
    )

    from archivist.evaluation_routes import install as install_evaluation_routes
    from archivist.index import current_version

    gcs: dict = {}

    def read_current_index() -> str | None:  # the live pointer, for new runs only
        if "store" not in gcs:
            gcs["store"] = make_store()
        return current_version(gcs["store"])

    install_evaluation_routes(
        app,
        bank,
        doc_store,
        task_queue,
        current_index or read_current_index,
        os.environ.get("GOOGLE_CLOUD_PROJECT"),
    )

    @app.get("/health", include_in_schema=False)
    async def healthz(request: Request):
        st: IndexState = request.app.state.index
        if st.retriever is None:
            return JSONResponse(
                {"status": "not_ready", "reason": st.reason}, status_code=503
            )
        m = st.retriever.manifest
        return {
            "status": "ok",
            "index_version": st.retriever.version,
            "build": build,
            "edition": m.edition,
            "chunk_count": m.chunk_count,
            "embedding_model": m.embedding_model,
        }

    @app.post("/api/ask")
    def ask(body: AskRequest, request: Request, _: None = Depends(enforce_ask_cap)):
        # sync route: the blocking model calls run in the threadpool, not the event loop
        if body.mode == "study" and body.form is None:
            raise ApiError(400, "validation", "Invalid request: form")
        if body.mode != "scenario" and body.clarification is not None:
            raise ApiError(400, "validation", "Invalid request: clarification")
        retriever = request.app.state.index.retriever
        if retriever is None:
            return _envelope(503, "not_ready", "The book index is not ready yet.")
        client = _model_client(request.app)
        c = body.clarification
        ask_client, outcome = client, {}
        if body.answer_model is not None:
            ask_client = _selected_client(request, client, body.answer_model, outcome)
        try:
            result = answer.ask(
                ask_client,
                retriever,
                tuning=request.app.state.tuning,
                mode=body.mode,
                form=body.form,
                question=body.question,
                clarification=(c.question, c.reply) if c else None,
            )
            if body.answer_model is not None:
                _report_models(result, body.answer_model, outcome.get("routed"))
            return result
        except quota.QuotaExhausted as exc:  # a retry or fallback found no slot left
            raise _limit_error(exc) from None
        except Busy as b:
            r = _envelope(
                503, "busy", "The assistant is busy. Try again in a few minutes."
            )
            r.headers["Retry-After"] = str(max(1, b.retry_after))
            return r

    @app.middleware("http")
    async def guard_and_log(request: Request, call_next):
        start, status = time.perf_counter(), 500
        try:
            try:
                response = _guard(request, settings) or await call_next(request)
            except Exception:  # generic body; the cause is never printed
                response = _envelope(500, "internal", "Something went wrong.")
            status = response.status_code
            response.headers.update(SECURITY_HEADERS)
            return response
        finally:  # metadata only: no bodies, queries, questions, answers or keys
            print(  # one JSON line on stdout (Cloud Logging parses it)
                json.dumps(
                    {
                        "method": request.method,
                        "path": request.url.path,
                        "status": status,
                        "latency_ms": round((time.perf_counter() - start) * 1000, 1),
                    }
                ),
                flush=True,
            )

    @app.exception_handler(ApiError)
    async def _api_error(_: Request, exc: ApiError):
        r = _envelope(exc.status, exc.error, exc.message)
        r.headers.update(exc.headers)
        return r

    @app.exception_handler(RequestValidationError)
    async def _validation(_: Request, exc: RequestValidationError):
        # field names only: no input values, no JSON character offsets
        fields = sorted(
            {
                ".".join(p for p in e["loc"][1:] if isinstance(p, str)) or "body"
                for e in exc.errors()
            }
        )
        return _envelope(400, "validation", "Invalid request: " + ", ".join(fields))

    @app.exception_handler(StarletteHTTPException)
    async def _http_error(_: Request, exc: StarletteHTTPException):
        # router-level 404/405 and any raised HTTPException: the Error envelope,
        # fixed text (never exc.detail), 405 keeps its Allow header
        if exc.status_code == 404:
            r = _envelope(404, "not_found", "Not found.")
        elif exc.status_code == 405:
            r = _envelope(405, "validation", "Method not allowed.")
        elif exc.status_code < 500:
            r = _envelope(exc.status_code, "validation", "Invalid request.")
        else:
            r = _envelope(exc.status_code, "internal", "Something went wrong.")
        for name, value in (exc.headers or {}).items():
            if name.lower() == "allow":
                r.headers["Allow"] = value
        return r

    if (static_dir / "index.html").is_file():
        # Explicit client routes only: /api and unknown paths 404, never index.html.
        for route in CLIENT_ROUTES:
            app.add_api_route(
                route,
                lambda: FileResponse(
                    static_dir / "index.html", headers={"Cache-Control": "no-cache"}
                ),
                methods=["GET", "HEAD"],
                include_in_schema=False,
            )
        if (static_dir / "assets").is_dir():
            app.mount("/assets", StaticFiles(directory=static_dir / "assets"))

    return app
