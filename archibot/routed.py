"""Generation through a selection plan with shared counters (evaluation v2, 5, 6, 17).

Each attempt reserves a counter slot first, so retries and free fallbacks are counted.
Fallback follows `selection.plan` order, which is free-only after the explicit choice.
A model-specific failure moves to the next candidate; an exhausted provider quota stops
the search (alternatives share it) and raises ProviderQuota. The actual model and the
reason the requested one was not used are returned so callers can report both.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable
from dataclasses import dataclass

from pydantic import BaseModel

from archibot.models import (
    RETRY_AFTER_CAP_S,
    Busy,
    Generated,
    ModelClient,
    ModelFailure,
    Transport,
    _parse,
)
from archibot.quota import Scope, UsageCounters
from archibot.selection import Plan

log = logging.getLogger(__name__)


class ProviderQuota(Exception):
    """The provider's free quota is exhausted; wait for its reset, never pay."""


class AllModelsFailed(Exception):
    def __init__(self, failures: dict[str, str]):
        super().__init__("all candidate models failed")
        self.failures = failures  # model id -> failure kind


class RateLimited(AllModelsFailed):
    """Every candidate failed and at least one only for a short rate limit, so the same
    call can succeed later. `retry_after` is the shortest stated wait in seconds."""

    def __init__(self, failures: dict[str, str], retry_after: int | None):
        super().__init__(failures)
        self.retry_after = retry_after


@dataclass(frozen=True)
class Routed:
    data: BaseModel
    requested_model: str
    actual_model: str
    fallback_reason: str | None  # why the requested model was not used


def generate(
    transport: Transport,
    counters: UsageCounters,
    plan: Plan,
    prompt: str,
    schema: type[BaseModel],
    *,
    scope: Scope,
    requested: str,
    timeout: float,
    prepaid: int = 0,
    remaining: Callable[[], float] | None = None,
) -> Routed:
    """`prepaid` attempts are already counted (the Ask route reserves the first).
    Raises QuotaExhausted (shared allowance), ProviderQuota or AllModelsFailed
    (RateLimited when waiting can help)."""
    failures: dict[str, str] = dict(plan.skipped)
    reason = plan.candidates[0].skip_reason  # why the explicit choice was skipped
    attempts, limited, waits = 0, False, []
    for cand in plan.candidates:
        if remaining and remaining() < timeout:
            break
        if attempts >= prepaid:
            counters.reserve(scope)
        attempts += 1
        started = time.monotonic()
        try:
            data = _parse(
                transport.generate(cand.model_id, prompt, schema, timeout), schema
            )
        except ModelFailure as f:
            if f.kind == "quota":
                log.warning("provider_quota model=%s", cand.model_id)
                raise ProviderQuota() from None
            failures[cand.model_id] = f.kind
            reason = reason or f.kind
            if f.kind == "rate":
                limited = True
                if f.retry_after is not None:
                    waits.append(f.retry_after)
            else:  # the transport already logs a rate limit
                log.warning(
                    "model_failed model=%s kind=%s status=%s seconds=%.1f",
                    cand.model_id,
                    f.kind,
                    f.status,
                    time.monotonic() - started,
                )
            continue
        return Routed(
            data,
            requested,
            cand.model_id,
            None if cand.model_id == requested else reason,
        )
    if limited:
        raise RateLimited(failures, min(waits, default=None))
    raise AllModelsFailed(failures)


def routed_client(
    client: ModelClient,
    counters: UsageCounters,
    plan: Plan,
    requested: str,
    scope: Scope,
    outcome: dict,
):
    """A `ModelClient` stand-in for answer.ask: embedding is unchanged (it stays tied to
    the index) and generation goes through `generate`; the first attempt is prepaid."""

    class _Routed:
        def embed(self, *args, **kwargs):
            return client.embed(*args, **kwargs)

        def generate(self, prompt, schema, remaining=None):
            try:
                r = generate(
                    client.transport,
                    counters,
                    plan,
                    prompt,
                    schema,
                    scope=scope,
                    requested=requested,
                    timeout=30,
                    prepaid=1,
                    remaining=remaining,
                )
            except (ProviderQuota, AllModelsFailed):
                raise Busy(RETRY_AFTER_CAP_S) from None
            outcome["routed"] = r
            return Generated(r.actual_model, r.data)  # type: ignore[arg-type]

    return _Routed()
