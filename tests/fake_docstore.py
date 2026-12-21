"""In-memory archivist.docstore.DocStore with Firestore-like transaction semantics.

`transact` serialises callbacks under a lock, buffers writes and commits them only if
the callback returns, so an exception leaves no partial state (as on Firestore).
"""

import copy
import threading


class _Tx:
    def __init__(self, docs):
        self._docs, self.writes = docs, []

    def get(self, collection, doc_id):
        doc = self._docs.get((collection, doc_id))
        return copy.deepcopy(doc)

    def set(self, collection, doc_id, doc):
        self.writes.append(((collection, doc_id), copy.deepcopy(doc)))

    def delete(self, collection, doc_id):
        self.writes.append(((collection, doc_id), None))


class FakeDocStore:
    def __init__(self):
        self.docs, self._lock = {}, threading.Lock()

    def transact(self, fn):
        with self._lock:
            tx = _Tx(self.docs)
            result = fn(tx)
            for key, doc in tx.writes:
                if doc is None:
                    self.docs.pop(key, None)
                else:
                    self.docs[key] = doc
            return result

    def find(self, collection, field, value):
        with self._lock:
            return [
                copy.deepcopy(d)
                for (c, _), d in self.docs.items()
                if c == collection and d.get(field) == value
            ]
