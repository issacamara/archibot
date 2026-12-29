"""Model client for the free Gemini API (ADR-007) or OpenRouter free models (ADR-008).

generate() tries the primary model, then the fallback; embed() uses the single
embedding model. Both raise Busy when nothing is available. Secrets come from the
environment only; prompts, answers and keys are never logged or put in exceptions.
"""

from __future__ import annotations

import json
import logging
import math
import os
import random
import threading
import urllib.error
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any, Literal, Protocol

from pydantic import BaseModel, ValidationError

log = logging.getLogger(__name__)

PRIMARY_TIMEOUT_S = 20
FALLBACK_TIMEOUT_S = 30
EMBED_TIMEOUT_S = 30
RATE_LIMIT_SKIP_S = 60
TRANSIENT_BASE_S = (
    5  # first skip after a 5xx/timeout/malformed answer; doubles per failure
)
TRANSIENT_CAP_S = 60
RETRY_AFTER_CAP_S = 300  # ADR-007: the UI says "try again in a few minutes"
EMBED_BATCH = 100
# Shared contract for index (ingest) and query (#15) embeddings: same model, same
# output dimensionality, L2-normalised; documents and queries differ only in task.
EMBEDDING_DIMS = 768
EmbedTask = Literal["document", "query"]
_TASK_TYPE = {"document": "RETRIEVAL_DOCUMENT", "query": "RETRIEVAL_QUERY"}

Role = Literal["primary", "fallback"]
FailureKind = Literal["rate", "quota", "server", "timeout", "malformed"]


class ModelFailure(Exception):
    """Fallback/backoff trigger: 429, quota, 5xx, timeout or malformed output."""

    def __init__(
        self,
        kind: FailureKind,
        retry_after: int | None = None,
        status: int | None = None,
    ):
        super().__init__(kind)
        self.kind = kind
        self.retry_after = retry_after  # seconds, when a rate limit states it
        self.status = status  # HTTP status, when the host answered with an error


class Rejected(Exception):
    """4xx validation error or safety refusal: never retried on another model.

    reason: "safety" (blocked content) or "bad_request" (bad key, unknown model,
    rejected schema or input: an operator problem, not a content verdict).
    status and model (HTTP status, model id) are safe to log; never the input or body.
    """

    def __init__(
        self,
        message: str = "",
        reason: str = "bad_request",
        status: int | None = None,
        model: str | None = None,
    ):
        super().__init__(message)
        self.reason = reason
        self.status = status
        self.model = model


class Busy(Exception):
    """No model available; retry_after is in seconds (for the Retry-After header)."""

    def __init__(self, retry_after: int):
        super().__init__(f"models busy, retry after {retry_after}s")
        self.retry_after = retry_after


class ConfigError(Exception):
    """Missing or unsupported configuration (names only, never values)."""


class Transport(Protocol):
    def generate(
        self, model: str, prompt: str, schema: type[BaseModel], timeout: float
    ) -> str: ...

    def embed(
        self,
        model: str,
        texts: list[str],
        timeout: float,
        dims: int | None = None,
        task: EmbedTask = "document",
    ) -> list[list[float]]: ...


@dataclass(frozen=True)
class Generated:
    model: Role
    data: BaseModel


@dataclass
class ModelClient:
    transport: Transport
    primary_model: str
    fallback_model: str
    embedding_model: str
    now: Callable[[], datetime] = lambda: datetime.now(UTC)
    rand: Callable[[], float] = random.random  # noqa: S311 - jitter, not security
    _skip_until: dict[str, datetime] = field(default_factory=dict)
    _failures: dict[str, int] = field(default_factory=dict)
    _lock: threading.Lock = field(default_factory=threading.Lock)

    def generate(
        self,
        prompt: str,
        schema: type[BaseModel],
        remaining: Callable[[], float] | None = None,
    ) -> Generated:
        """`remaining` (seconds left in the caller's deadline): a model whose timeout
        exceeds it is not started, so the call cannot overrun the deadline."""
        for role, model, timeout in (
            ("primary", self.primary_model, PRIMARY_TIMEOUT_S),
            ("fallback", self.fallback_model, FALLBACK_TIMEOUT_S),
        ):
            if self._skipped(role) or (remaining and remaining() < timeout):
                continue
            try:
                text = self.transport.generate(model, prompt, schema, timeout)
                data = _parse(text, schema)
            except ModelFailure as f:
                self._mark(role, f.kind)
                continue
            with self._lock:
                self._failures.pop(role, None)
            return Generated(role, data)
        raise Busy(self._retry_after(("primary", "fallback")))

    def embed(
        self,
        texts: list[str],
        task: EmbedTask = "document",
        dims: int = EMBEDDING_DIMS,
    ) -> list[list[float]]:
        """L2-normalised vectors of `dims` values; pass task="query" for questions."""
        if not texts:
            return []
        if self._skipped("embedding"):
            raise Busy(self._retry_after(("embedding",)))
        out: list[list[float]] = []
        try:
            for i in range(0, len(texts), EMBED_BATCH):
                batch = texts[i : i + EMBED_BATCH]
                vectors = self.transport.embed(
                    self.embedding_model, batch, EMBED_TIMEOUT_S, dims, task
                )
                if len(vectors) != len(batch) or not all(vectors):
                    raise ModelFailure("malformed")
                out.extend(_normalise(v) for v in vectors)
        except ModelFailure as f:
            self._mark("embedding", f.kind)
            raise Busy(self._retry_after(("embedding",))) from None
        with self._lock:
            self._failures.pop("embedding", None)
        return out

    def _skipped(self, key: str) -> bool:
        with self._lock:
            until = self._skip_until.get(key)
        return until is not None and self.now() < until

    def _mark(self, key: str, kind: FailureKind) -> None:
        now = self.now()
        with self._lock:
            if kind == "quota":
                # shortcut: daily quota resets at midnight Pacific; 08:00 UTC is exact
                # in winter, an hour late in summer. Use tzdata if that ever matters.
                reset = now.replace(hour=8, minute=0, second=0, microsecond=0)
                until = reset if reset > now else reset + timedelta(days=1)
            elif kind == "rate":
                until = now + timedelta(seconds=RATE_LIMIT_SKIP_S)
            else:
                n = self._failures.get(key, 0) + 1
                self._failures[key] = n
                delay = min(TRANSIENT_CAP_S, TRANSIENT_BASE_S * 2 ** (n - 1))
                until = now + timedelta(seconds=delay * (0.5 + self.rand() / 2))
            # never shorten an existing skip (e.g. late rate limit after quota)
            self._skip_until[key] = max(until, self._skip_until.get(key, until))
        log.warning("model_unavailable role=%s kind=%s", key, kind)

    def _retry_after(self, keys: tuple[str, ...]) -> int:
        now = self.now()
        with self._lock:
            skips = dict(self._skip_until)
        waits = [
            (skips[k] - now).total_seconds()
            for k in keys
            if k in skips and skips[k] > now
        ]
        # Nothing flagged (e.g. skips expired mid-call): suggest the transient base.
        wait = min(waits) if waits else TRANSIENT_BASE_S
        return max(1, min(RETRY_AFTER_CAP_S, math.ceil(wait)))


def _normalise(v: list[float]) -> list[float]:
    norm = math.sqrt(sum(x * x for x in v))
    if not math.isfinite(norm) or norm == 0:
        raise ModelFailure("malformed")
    return [x / norm for x in v]


def _parse(text: str | None, schema: type[BaseModel]) -> BaseModel:
    if not text or not text.strip():
        raise ModelFailure("malformed")
    try:
        return schema.model_validate_json(text)
    except ValidationError:
        raise ModelFailure("malformed") from None


_BLOCKED = {"SAFETY", "PROHIBITED_CONTENT", "BLOCKLIST", "SPII"}


class GenaiTransport:
    """google-genai implementation; the client is injectable for tests."""

    def __init__(self, client: Any):
        self.client = client

    def generate(
        self, model: str, prompt: str, schema: type[BaseModel], timeout: float
    ) -> str:
        from google.genai import types

        cfg = types.GenerateContentConfig(
            response_mime_type="application/json",
            response_schema=schema,
            http_options=types.HttpOptions(timeout=int(timeout * 1000)),
        )
        try:
            resp = self.client.models.generate_content(
                model=model, contents=prompt, config=cfg
            )
        except Exception as e:
            raise _translate(e, model) from None
        fb = getattr(resp, "prompt_feedback", None)
        if fb is not None and getattr(fb, "block_reason", None):
            raise Rejected("blocked", reason="safety")
        for cand in getattr(resp, "candidates", None) or []:
            reason = getattr(cand.finish_reason, "name", str(cand.finish_reason))
            if reason in _BLOCKED:
                raise Rejected("blocked", reason="safety")
        return resp.text or ""

    def embed(
        self,
        model: str,
        texts: list[str],
        timeout: float,
        dims: int | None = None,
        task: EmbedTask = "document",
    ) -> list[list[float]]:
        from google.genai import types

        cfg = types.EmbedContentConfig(
            task_type=_TASK_TYPE[task],
            output_dimensionality=dims,
            http_options=types.HttpOptions(timeout=int(timeout * 1000)),
        )
        try:
            resp = self.client.models.embed_content(
                model=model, contents=texts, config=cfg
            )
        except Exception as e:
            raise _translate(e, model) from None
        return [list(e.values or []) for e in resp.embeddings or []]


def _is_daily_quota(exc: Any) -> bool:
    # Message, status and error details (quota ids such as
    # GenerateRequestsPerDayPerProjectPerModel); unknown fails safe to rate limit.
    text = f"{exc.status} {exc.message} {getattr(exc, 'details', '')}"
    text = "".join(text.lower().split()).replace("_", "")
    return "perday" in text


def _translate(exc: Exception, model: str | None = None) -> Exception:
    """Map a client exception to ModelFailure/Rejected without carrying its text."""
    # google-genai raises httpx2 (not httpx, a dev-only dependency) exceptions.
    import httpx2 as httpx
    from google.genai import errors

    if isinstance(exc, httpx.TimeoutException | TimeoutError):
        return ModelFailure("timeout")
    if isinstance(exc, errors.APIError):
        code = exc.code
        if code == 429 or exc.status == "RESOURCE_EXHAUSTED":
            return ModelFailure("quota" if _is_daily_quota(exc) else "rate")
        if code >= 500:
            return ModelFailure("server")
        return Rejected(f"http {code}", status=code, model=model)
    if isinstance(exc, httpx.TransportError):
        return ModelFailure("server")
    return exc


OPENROUTER_URL = "https://openrouter.ai/api/v1"


def _http_post(
    url: str, key: str, body: dict, timeout: float
) -> tuple[int, Any, str | None]:
    """POST JSON; returns (status, parsed body or None, Retry-After header or None);
    no raise on HTTP status."""
    req = urllib.request.Request(  # noqa: S310 - fixed https URL
        url,
        data=json.dumps(body).encode(),
        headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:  # noqa: S310
            return r.status, json.load(r), None
    except urllib.error.HTTPError as e:
        retry_after = e.headers.get("Retry-After")
        try:
            return e.code, json.load(e), retry_after
        except ValueError:
            return e.code, None, retry_after


def _seconds(header: str | None) -> int | None:
    """Retry-After as whole seconds; the HTTP-date form counts as not stated."""
    text = (header or "").strip()
    return int(text) if text.isascii() and text.isdigit() and len(text) < 10 else None


def _is_daily_limit(data: Any) -> bool:
    msg = ""
    if isinstance(data, dict) and isinstance(data.get("error"), dict):
        msg = str(data["error"].get("message", ""))
    return "perday" in "".join(msg.lower().split()).replace("-", "").replace("_", "")


class OpenRouterTransport:
    """OpenRouter implementation (ADR-008); `post` is injectable for tests."""

    def __init__(
        self,
        api_key: str,
        post: Callable[..., tuple[int, Any, str | None]] = _http_post,
    ):
        self._key = api_key
        self._post = post

    def _call(self, path: str, body: dict, timeout: float) -> dict:
        model = body.get("model")
        try:
            status, data, header = self._post(
                f"{OPENROUTER_URL}{path}", self._key, body, timeout
            )
        except TimeoutError:
            raise ModelFailure("timeout") from None
        except (urllib.error.URLError, OSError):
            raise ModelFailure("server") from None
        # Free providers sometimes answer 200 with an error object instead of a result.
        if isinstance(data, dict) and isinstance(data.get("error"), dict):
            code = data["error"].get("code")
            status = code if isinstance(code, int) and status == 200 else status
            if status == 200:
                raise ModelFailure("server", status=status)
        if status == 200 and isinstance(data, dict):
            return data
        if status == 429:
            if _is_daily_limit(data):
                raise ModelFailure("quota")
            retry_after = _seconds(header)
            # who throttled, never the message: it is provider text
            error = data.get("error") if isinstance(data, dict) else None
            meta = error.get("metadata") if isinstance(error, dict) else None
            upstream = isinstance(meta, dict) and meta.get("provider_name")
            log.warning(
                "rate_limited model=%s source=%s retry_after=%s",
                model,
                "provider" if upstream else "openrouter",
                retry_after,
            )
            raise ModelFailure("rate", retry_after)
        if status in (408, 504):
            raise ModelFailure("timeout", status=status)
        if status >= 500:
            raise ModelFailure("server", status=status)
        if status in (404, 410):
            # Free models are withdrawn without notice; log the model id only.
            log.error("model_withdrawn status=%s model=%s", status, model)
        raise Rejected(f"http {status}", status=status, model=model)

    def generate(
        self, model: str, prompt: str, schema: type[BaseModel], timeout: float
    ) -> str:
        # json_object plus the schema in the prompt: every probed free model accepts it,
        # while strict json_schema is not portable across providers (the reply is
        # validated against `schema` by the caller either way).
        full = (
            f"{prompt}\n\nReply with one JSON object only, matching this JSON Schema:\n"
            f"{json.dumps(schema.model_json_schema())}"
        )
        data = self._call(
            "/chat/completions",
            {
                "model": model,
                "messages": [{"role": "user", "content": full}],
                "response_format": {"type": "json_object"},
                "temperature": 0,
            },
            timeout,
        )
        try:
            text = data["choices"][0]["message"].get("content") or ""
        except (KeyError, IndexError, TypeError, AttributeError):
            raise ModelFailure("malformed") from None
        text = text.strip()
        if text.startswith("```"):  # some models fence the JSON
            text = text.strip("`").removeprefix("json").strip()
        return text

    def embed(
        self,
        model: str,
        texts: list[str],
        timeout: float,
        dims: int | None = None,
        task: EmbedTask = "document",
    ) -> list[list[float]]:
        # The OpenRouter API has no query/document parameter: `task` is ignored.
        body: dict[str, Any] = {
            "model": model,
            "input": texts,
            "encoding_format": "float",
        }
        if dims:
            body["dimensions"] = dims
        data = self._call("/embeddings", body, timeout)
        try:
            rows = sorted(data["data"], key=lambda d: d["index"])
            return [[float(x) for x in d["embedding"]] for d in rows]
        except (KeyError, TypeError, ValueError):
            raise ModelFailure("malformed") from None


def from_env(env: dict[str, str] | None = None) -> ModelClient:
    """Build the real client from env (Cloud Run injects the Secret Manager key)."""
    env = os.environ if env is None else env
    # Terraform variable model_backend (ADR-007, ADR-008); "vertex" is a later path.
    backend = env.get("MODEL_BACKEND", "gemini_api")
    if backend not in ("gemini_api", "openrouter"):
        raise ConfigError(
            "MODEL_BACKEND: only 'gemini_api' and 'openrouter' are implemented"
        )
    key_name = "OPENROUTER_API_KEY" if backend == "openrouter" else "GEMINI_API_KEY"
    names = (
        key_name,
        "PRIMARY_MODEL_ID",
        "FALLBACK_MODEL_ID",
        "EMBEDDING_MODEL_ID",
    )
    missing = [n for n in names if not env.get(n)]
    if missing:
        raise ConfigError("missing env: " + ", ".join(missing))
    if backend == "openrouter":
        transport: Transport = OpenRouterTransport(env[key_name])
    else:
        from google import genai

        transport = GenaiTransport(genai.Client(api_key=env[key_name]))
    return ModelClient(
        transport,
        env["PRIMARY_MODEL_ID"],
        env["FALLBACK_MODEL_ID"],
        env["EMBEDDING_MODEL_ID"],
    )
