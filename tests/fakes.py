"""Fakes for archivist.models, reusable by other modules' tests.

Script outcomes per model id; an outcome is a JSON string / vector list (returned) or an
exception (raised). The last outcome repeats once the script is exhausted.
"""

from datetime import UTC, datetime, timedelta

from archivist.models import ModelClient

PRIMARY, FALLBACK, EMBED = "primary-model", "fallback-model", "embed-model"


class FakeTransport:
    def __init__(self, script=None):
        self.script = {k: list(v) for k, v in (script or {}).items()}
        self.calls = []  # (kind, model, timeout)

    def _next(self, kind, model, timeout):
        self.calls.append((kind, model, timeout))
        outcomes = self.script.get(model) or ['{"text": "ok"}']
        out = outcomes.pop(0) if len(outcomes) > 1 else outcomes[0]
        if isinstance(out, Exception):
            raise out
        return out

    def generate(self, model, prompt, schema, timeout):
        return self._next("generate", model, timeout)

    def embed(self, model, texts, timeout, dims=None, task="document"):
        self.embed_args = getattr(self, "embed_args", []) + [(dims, task)]
        out = self._next("embed", model, timeout)
        return out if out != '{"text": "ok"}' else [[0.1, 0.2] for _ in texts]

    def count(self, model):
        return sum(1 for _, m, _ in self.calls if m == model)


class FakeClock:
    def __init__(self, start=None):
        self.t = start or datetime(2026, 12, 1, 12, 0, tzinfo=UTC)

    def __call__(self):
        return self.t

    def advance(self, seconds):
        self.t += timedelta(seconds=seconds)


def make_client(script=None, clock=None):
    transport = FakeTransport(script)
    client = ModelClient(
        transport, PRIMARY, FALLBACK, EMBED, now=clock or FakeClock(), rand=lambda: 1.0
    )
    return client, transport


class FakeStore:
    """In-memory object store implementing archivist.index.Store."""

    def __init__(self, objects=None):
        self.objects = dict(objects or {})
        self.puts = []  # names in write order

    def get(self, name):
        return self.objects.get(name)

    def put(self, name, data):
        self.objects[name] = data
        self.puts.append(name)

    def list(self, prefix):
        return sorted(n for n in self.objects if n.startswith(prefix))

    def delete(self, name):
        del self.objects[name]


class FakeEntryStore:
    """In-memory archivist.entries.EntryStore; `fail` makes every call raise."""

    def __init__(self):
        self.docs, self.fail = {}, None

    def _check(self):
        if self.fail:
            raise self.fail

    def create(self, entry_id, doc):
        self._check()
        assert entry_id not in self.docs
        self.docs[entry_id] = dict(doc)

    def list(self, limit):
        self._check()
        rows = [{**d, "id": i} for i, d in self.docs.items()]
        rows.sort(key=lambda d: (d["created_at"], d["id"]), reverse=True)
        return rows[:limit]

    def update(self, entry_id, fields):
        self._check()
        if entry_id not in self.docs:
            return None
        self.docs[entry_id].update(fields)
        return {**self.docs[entry_id], "id": entry_id}

    def delete(self, entry_id):
        self._check()
        return self.docs.pop(entry_id, None) is not None


class FakeCatalogStore:
    def __init__(self, doc=None):
        self.doc = doc

    def load(self):
        return self.doc

    def save(self, doc):
        self.doc = doc


class FakePreferenceStore:
    """In-memory archivist.preferences.PreferenceStore (compare-and-set on version)."""

    def __init__(self):
        self.docs = {}

    def get(self, owner):
        return self.docs.get(owner)

    def put(self, owner, doc, expected_version):
        from archivist.preferences import stored_version

        current = stored_version(self.docs.get(owner))
        if current != expected_version:
            return False
        self.docs[owner] = dict(doc)
        return True
