"""OpenRouter model catalog (evaluation v2, decision 15).

The compatible-model list is cached for 24 hours (Firestore, shared by instances) and
refreshed on demand. A failed refresh keeps the last good snapshot. Models that leave
the listing are retained as unavailable so owner choices can be explained, never
silently reused. Unknown prices never count as free. Embedding models are excluded:
the embedding configuration stays tied to the index.
"""

from __future__ import annotations

import json
import logging
import threading
import urllib.error
import urllib.request
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any, Literal, Protocol

from pydantic import BaseModel, ValidationError

log = logging.getLogger(__name__)

CATALOG_URL = "https://openrouter.ai/api/v1/models"
CATALOG_TTL = timedelta(hours=24)
FETCH_TIMEOUT_S = 15
Role = Literal["answer", "judge"]


class ModelInfo(BaseModel):
    id: str
    provider: str
    name: str
    roles: list[Role]
    context_length: int | None = None
    prompt_price: float | None = None  # USD per token; None when unknown
    completion_price: float | None = None
    available: bool = True
    free: bool = False
    new: bool = False  # first seen by the latest refresh
    price_changed: bool = False  # prices differ from the previous snapshot


class Snapshot(BaseModel):
    refreshed_at: str
    models: list[ModelInfo]

    def get(self, model_id: str) -> ModelInfo | None:
        return next((m for m in self.models if m.id == model_id), None)


class CatalogUnavailable(Exception):
    """No cached snapshot and the provider listing could not be read."""


class CatalogStore(Protocol):
    def load(self) -> dict | None: ...
    def save(self, doc: dict) -> None: ...


class FirestoreCatalogStore:
    def __init__(self, project: str | None = None):
        from google.cloud import firestore  # runtime dependency, imported lazily

        self._ref = (
            firestore.Client(project=project)
            .collection("evaluation_config")
            .document("model_catalog")
        )

    def load(self):
        snap = self._ref.get()
        return snap.to_dict() if snap.exists else None

    def save(self, doc):
        self._ref.set(doc)


def _price(value: Any) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if number >= 0 else None  # OpenRouter uses -1 for variable prices


def parse_listing(payload: Any) -> dict[str, ModelInfo]:
    """Keep text-generation models; judge needs structured output support."""
    rows = payload.get("data") if isinstance(payload, dict) else None
    if not isinstance(rows, list):
        raise ValueError("unexpected catalog payload")
    out: dict[str, ModelInfo] = {}
    for row in rows:
        try:
            model_id = row["id"]
            arch = row.get("architecture") or {}
            outputs = arch.get("output_modalities") or ["text"]
            if "text" not in outputs or "embeddings" in outputs:
                continue
            params = row.get("supported_parameters") or []
            roles: list[Role] = ["answer"]
            if "structured_outputs" in params or "response_format" in params:
                roles.append("judge")
            pricing = row.get("pricing") or {}
            prompt, completion = (
                _price(pricing.get("prompt")),
                _price(pricing.get("completion")),
            )
            context = row.get("context_length")
            out[model_id] = ModelInfo(
                id=model_id,
                provider=model_id.split("/", 1)[0],
                name=str(row.get("name") or model_id),
                roles=roles,
                context_length=context if isinstance(context, int) else None,
                prompt_price=prompt,
                completion_price=completion,
                free=prompt == 0 and completion == 0,
            )
        except (KeyError, TypeError, AttributeError, ValidationError):
            continue  # one malformed row must not hide the rest of the catalog
    return out


def _http_get(url: str, timeout: float) -> Any:
    req = urllib.request.Request(url)  # noqa: S310 - fixed https URL
    with urllib.request.urlopen(req, timeout=timeout) as r:  # noqa: S310
        return json.load(r)


def _iso(dt: datetime) -> str:
    return dt.astimezone(UTC).isoformat(timespec="seconds").replace("+00:00", "Z")


class Catalog:
    def __init__(
        self,
        store: CatalogStore,
        fetch: Callable[[str, float], Any] = _http_get,
        now: Callable[[], datetime] = lambda: datetime.now(UTC),
    ):
        self._store, self._fetch, self._now = store, fetch, now
        self._lock = threading.Lock()

    def _cached(self) -> Snapshot | None:
        doc = self._store.load()
        try:
            return Snapshot.model_validate(doc) if doc else None
        except ValidationError:
            return None

    def snapshot(self, refresh: bool = False) -> Snapshot:
        """Cached snapshot; fetched again when older than 24 hours or on request.
        A failed fetch returns the stale snapshot, or raises if there is none."""
        with self._lock:
            current = self._cached()
            if current and not refresh:
                age = self._now() - datetime.fromisoformat(current.refreshed_at)
                if age < CATALOG_TTL:
                    return current
            try:
                fresh = parse_listing(self._fetch(CATALOG_URL, FETCH_TIMEOUT_S))
            except (ValueError, OSError, urllib.error.URLError) as e:
                log.warning("catalog_refresh_failed type=%s", type(e).__name__)
                if current:
                    return current
                raise CatalogUnavailable from None
            merged = self._merge(current, fresh)
            self._store.save(merged.model_dump())
            return merged

    def _merge(self, old: Snapshot | None, fresh: dict[str, ModelInfo]) -> Snapshot:
        previous = {m.id: m for m in old.models} if old else {}
        models = []
        for m in fresh.values():
            before = previous.get(m.id)
            if before:
                m.price_changed = (before.prompt_price, before.completion_price) != (
                    m.prompt_price,
                    m.completion_price,
                )
            else:
                m.new = bool(old)  # the first ever listing is not "new"
            models.append(m)
        # Retired: keep, flagged unavailable, so choices are explained and not reused.
        models += [
            m.model_copy(update={"available": False, "new": False})
            for i, m in previous.items()
            if i not in fresh
        ]
        models.sort(key=lambda m: m.id)
        return Snapshot(refreshed_at=_iso(self._now()), models=models)
