"""Small transactional document store seam shared by evaluation runs and index pins.

Services written against `DocStore` run unchanged on Firestore and on the in-memory
fake used by tests. Writes inside a transaction are buffered and applied at commit, so
every read happens before any write (a Firestore requirement) and a failed callback
leaves nothing behind. Callbacks may run more than once on contention: keep them free
of side effects other than `tx` calls.
"""

from __future__ import annotations

import random
import time
from collections.abc import Callable
from typing import Protocol, TypeVar

T = TypeVar("T")


class CommitExhausted(Exception):
    """The store gave up after its commit attempts (contention): nothing was
    committed. Safe to retry, so the API maps it to a retryable 503."""


class Tx(Protocol):
    def get(self, collection: str, doc_id: str) -> dict | None: ...
    def set(self, collection: str, doc_id: str, doc: dict) -> None: ...
    def delete(self, collection: str, doc_id: str) -> None: ...


class DocStore(Protocol):
    def transact(self, fn: Callable[[Tx], T]) -> T: ...

    def find(self, collection: str, field: str, value: str) -> list[dict]:
        """Committed documents whose `field` equals `value` (not transactional)."""
        ...


class _FirestoreTx:
    def __init__(self, client, tx):
        self._client, self._tx, self.writes = client, tx, []

    def _ref(self, collection, doc_id):
        return self._client.collection(collection).document(doc_id)

    def get(self, collection, doc_id):
        snap = self._ref(collection, doc_id).get(transaction=self._tx)
        return snap.to_dict() if snap.exists else None

    def set(self, collection, doc_id, doc):
        self.writes.append(("set", self._ref(collection, doc_id), doc))

    def delete(self, collection, doc_id):
        self.writes.append(("delete", self._ref(collection, doc_id), None))


class FirestoreDocStore:
    """The client is created on first use so a missing credential surfaces as a call
    failure that callers can handle, not as an import-time or startup crash."""

    MAX_ATTEMPTS = 20
    OUTER_ATTEMPTS = 6  # whole-transaction retries after the client's own

    def __init__(self, project: str | None = None):
        self._project, self._client = project, None

    def _db(self):
        if self._client is None:
            from google.cloud import firestore  # runtime dependency, imported lazily

            self._client = firestore.Client(project=self._project)
        return self._client

    def transact(self, fn):
        from google.api_core.exceptions import Aborted
        from google.cloud import firestore

        db = self._db()

        @firestore.transactional
        def run(tx):
            wrapped = _FirestoreTx(db, tx)
            result = fn(wrapped)
            for op, ref, doc in wrapped.writes:
                if op == "set":
                    tx.set(ref, doc)
                else:
                    tx.delete(ref)
            return result

        for attempt in range(self.OUTER_ATTEMPTS):
            try:
                return run(db.transaction(max_attempts=self.MAX_ATTEMPTS))
            except (ValueError, Aborted) as e:
                # the client gave up on contention (ValueError "Failed to commit");
                # other ValueErrors come from the callback and are not retried
                if isinstance(e, ValueError) and "Failed to commit" not in str(e):
                    raise
                if attempt == self.OUTER_ATTEMPTS - 1:
                    raise CommitExhausted(type(e).__name__) from e
                time.sleep(random.uniform(0.02, 0.2))  # noqa: S311 - jitter only

    def find(self, collection, field, value):
        query = self._db().collection(collection).where(field, "==", value)
        return [d.to_dict() for d in query.stream()]
