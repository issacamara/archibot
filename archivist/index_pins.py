"""Reference registry that protects GCS index versions used by evaluation runs.

Firestore `evaluation_index_pins/{version}` holds {version, runs, claimed}. A run pins
the version it evaluates in the same transaction that creates it. Cleanup claims only
versions with no references in a transaction, and a claimed version can no longer be
pinned, so a new run can never start on an index that is being deleted. Because the
claim and the pin read and write the same document, one of two racing transactions
always loses and retries: the pin fails with `IndexClaimed` (the caller re-reads the
current index) or the claim finds the reference and skips the version.
"""

from __future__ import annotations

import logging

from archivist.docstore import DocStore, Tx

log = logging.getLogger("archivist.index_pins")

COLLECTION = "evaluation_index_pins"


class IndexClaimed(Exception):
    """The index version is being (or has been) deleted and cannot be pinned."""


def pin(tx: Tx, version: str, run_id: str) -> None:
    doc = tx.get(COLLECTION, version) or {
        "version": version,
        "runs": [],
        "claimed": False,
    }
    if doc["claimed"]:
        raise IndexClaimed(version)
    if run_id not in doc["runs"]:
        doc["runs"] = sorted({*doc["runs"], run_id})
    tx.set(COLLECTION, version, doc)


def unpin(tx: Tx, version: str, run_id: str) -> None:
    doc = tx.get(COLLECTION, version)
    if doc is None:
        return
    doc["runs"] = [r for r in doc["runs"] if r != run_id]
    if doc["runs"] or doc["claimed"]:
        tx.set(COLLECTION, version, doc)
    else:
        tx.delete(COLLECTION, version)


class PinRegistry:
    """Cleanup-side view of the registry."""

    def __init__(self, store: DocStore):
        self._store = store

    def pinned(self, version: str) -> bool:
        return bool(
            self._store.transact(lambda tx: tx.get(COLLECTION, version) or {}).get(
                "runs"
            )
        )

    def claim(self, versions: list[str]) -> list[str]:
        """The subset of `versions` with no references, now closed to new pins.
        Claiming again after a crashed cleanup succeeds, so deletion can be retried."""

        def one(version):
            def tx_fn(tx):
                doc = tx.get(COLLECTION, version) or {"version": version, "runs": []}
                if doc["runs"]:
                    return False
                tx.set(COLLECTION, version, {**doc, "claimed": True})
                return True

            return self._store.transact(tx_fn)

        return [v for v in versions if one(v)]

    def finish(self, versions: list[str]) -> None:
        """Forget claims whose objects are gone (names are never reused)."""
        for version in versions:
            self._store.transact(lambda tx, v=version: tx.delete(COLLECTION, v))
