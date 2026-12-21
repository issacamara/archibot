"""Generation through a selection plan with shared counters (evaluation v2, 5, 6, 17).

Each attempt reserves a counter slot first, so retries and free fallbacks are counted.
Fallback follows `selection.plan` order, which is free-only after the explicit choice.
A model-specific failure moves to the next candidate; an exhausted provider quota stops
the search (alternatives share it) and raises ProviderQuota. The actual model and the
reason the requested one was not used are returned so callers can report both.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass

from pydantic import BaseModel

from archivist.models import (
    RETRY_AFTER_CAP_S,
    Busy,
    Generated,
    ModelClient,
    ModelFailure,
    Transport,
    _parse,
)
from archivist.quota import Scope, UsageCounters
from archivist.selection import Plan

log = logging.getLogger(__name__)


class ProviderQuota(Exception):
    """The provider's free quota is exhausted; wait for its reset, never pay."""


class AllModelsFailed(Exception):
    def __init__(self, failures: dict[str, str]):
        super().__init__("all candidate models failed")
        self.failures = failures  # model id -> failure kind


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
    Raises QuotaExhausted (shared allowance), ProviderQuota or AllModelsFailed."""
    failures: dict[str, str] = dict(plan.skipped)
    reason = plan.candidates[0].skip_reason  # why the explicit choice was skipped
    attempts = 0
    for cand in plan.candidates:
        if remaining and remaining() < timeout:
            break
        if attempts >= prepaid:
            counters.reserve(scope)
        attempts += 1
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
            continue
        return Routed(
            data,
            requested,
            cand.model_id,
            None if cand.model_id == requested else reason,
        )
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
