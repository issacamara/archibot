"""Shared UTC daily usage counters for Ask and the evaluation worker (evaluation v2).

One Firestore document per UTC day, `usage_counters/{YYYY-MM-DD}`, holds `total`,
`interactive` and `evaluation`. A slot is reserved in one transaction before every
external model attempt: the total must stay below the daily limit (200 generation and
judge calls across both services) and evaluation below its own cap (150), which
reserves 50 calls for interactive use. Retries and fallbacks each reserve a slot. The
counters are request counts only: there are no monetary limits. No transaction is held
open while a provider is called.
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Literal, Protocol

log = logging.getLogger(__name__)

Scope = Literal["interactive", "evaluation"]
DEFAULT_TOTAL_LIMIT = 200
DEFAULT_EVALUATION_LIMIT = 150
COLLECTION = "usage_counters"


class QuotaExhausted(Exception):
    """No slot is left today; `resets_at` is the next UTC midnight."""

    def __init__(self, scope: Scope, resets_at: datetime):
        super().__init__(f"{scope} quota exhausted")
        self.scope, self.resets_at = scope, resets_at


class UsageStore(Protocol):
    def reserve(
        self, day: str, scope: Scope, total_limit: int, scope_limit: int | None
    ) -> bool:
        """Atomically add one call when total < total_limit and, if scope_limit is
        set, the scope's count < scope_limit. False when no slot is left."""
        ...

    def read(self, day: str) -> dict[str, int]: ...


class FirestoreUsageStore:
    def __init__(self, project: str | None = None):
        from google.cloud import firestore  # runtime dependency, imported lazily

        self._fs = firestore
        self._client = firestore.Client(project=project)
        self._col = self._client.collection(COLLECTION)

    def reserve(self, day, scope, total_limit, scope_limit):
        ref = self._col.document(day)

        @self._fs.transactional
        def run(tx) -> bool:
            snap = ref.get(transaction=tx)
            doc = snap.to_dict() or {} if snap.exists else {}
            total, used = int(doc.get("total", 0)), int(doc.get(scope, 0))
            if total >= total_limit or (
                scope_limit is not None and used >= scope_limit
            ):
                return False
            tx.set(ref, {**doc, "total": total + 1, scope: used + 1})
            return True

        return run(self._client.transaction())

    def read(self, day):
        snap = self._col.document(day).get()
        doc = snap.to_dict() or {} if snap.exists else {}
        return {k: int(doc.get(k, 0)) for k in ("total", "interactive", "evaluation")}


class LazyFirestoreStore:
    """Connects to Firestore on first use, so the app starts without credentials."""

    def __init__(self, project: str | None = None):
        self._project, self._store = project, None
        self._lock = threading.Lock()

    def _get(self) -> FirestoreUsageStore:
        with self._lock:
            if self._store is None:
                self._store = FirestoreUsageStore(self._project)
            return self._store

    def reserve(self, day, scope, total_limit, scope_limit):
        return self._get().reserve(day, scope, total_limit, scope_limit)

    def read(self, day):
        return self._get().read(day)


def utc_now() -> datetime:
    return datetime.now(UTC)


def next_reset(now: datetime) -> datetime:
    """The next UTC midnight."""
    return datetime.combine(now.date() + timedelta(days=1), datetime.min.time(), UTC)


@dataclass
class UsageCounters:
    """Reserve call slots against the shared daily allowance."""

    store: UsageStore
    total_limit: int = DEFAULT_TOTAL_LIMIT
    evaluation_limit: int = DEFAULT_EVALUATION_LIMIT
    now: Callable[[], datetime] = utc_now

    def reserve(self, scope: Scope) -> None:
        """Count one external attempt or raise QuotaExhausted."""
        moment = self.now()
        cap = self.evaluation_limit if scope == "evaluation" else None
        if not self.store.reserve(
            moment.date().isoformat(), scope, self.total_limit, cap
        ):
            raise QuotaExhausted(scope, next_reset(moment))

    def used(self) -> dict[str, int]:
        return self.store.read(self.now().date().isoformat())
