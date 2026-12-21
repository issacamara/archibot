"""Model selection policy for Ask and evaluation (evaluation v2, decisions 5, 6, 20).

Pure functions over a catalog snapshot and owner preferences. Paid models are used only
when explicitly selected and the owner opted in; automatic fallback is free-only with
known zero prices; the judge never reuses the actual answer model or an alias of it.
The embedding model is never a candidate: it stays tied to the index.
"""

from __future__ import annotations

from dataclasses import dataclass

from archivist.catalog import ModelInfo, Role, Snapshot
from archivist.preferences import Preferences, canonical


@dataclass(frozen=True)
class Candidate:
    model_id: str
    fallback: bool  # an automatic free fallback, not the selected model
    skip_reason: str | None = None  # why the selected model was not used, if so


@dataclass(frozen=True)
class Plan:
    candidates: tuple[Candidate, ...]
    skipped: dict[str, str]  # model id -> reason it was not used


class NoEligibleModel(Exception):
    def __init__(self, skipped: dict[str, str]):
        super().__init__("no eligible model")
        self.skipped = skipped


def _why_not(
    info: ModelInfo | None, role: Role, prefs: Preferences, explicit: bool
) -> str | None:
    if info is None:
        return "unknown"
    if not info.available:
        return "retired"
    if role not in info.roles:
        return "incompatible"
    if not info.free and not (explicit and prefs.paid_opt_in):
        return "paid_not_allowed"  # includes a free model whose price has changed
    return None


def plan(
    role: Role,
    snapshot: Snapshot,
    prefs: Preferences,
    requested: str | None = None,
    exclude: tuple[str, ...] = (),
) -> Plan:
    """Ordered candidates: the explicit choice first, then the owner's free fallbacks.
    `exclude` removes models and aliases, e.g. the actual answer model for a judge."""
    banned = {canonical(m) for m in exclude}
    explicit_id = requested or (
        prefs.answer_model if role == "answer" else prefs.judge_model
    )
    skipped: dict[str, str] = {}
    candidates: list[Candidate] = []
    reason: str | None = None
    for model_id, explicit in [(explicit_id, True)] + [
        (m, False) for m in prefs.free_fallbacks
    ]:
        if model_id in skipped or any(c.model_id == model_id for c in candidates):
            continue
        if canonical(model_id) in banned:
            skipped[model_id] = "not_independent"
        elif why := _why_not(snapshot.get(model_id), role, prefs, explicit):
            skipped[model_id] = why
        else:
            candidates.append(Candidate(model_id, not explicit, reason))
            continue
        if explicit:
            reason = skipped[model_id]
    if not candidates:
        raise NoEligibleModel(skipped)
    return Plan(tuple(candidates), skipped)
