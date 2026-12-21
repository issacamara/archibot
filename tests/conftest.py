import pytest

from tests.usage_fakes import FakeUsageStore


@pytest.fixture(autouse=True)
def in_memory_usage_counters(monkeypatch):
    """Apps built without an injected usage store use a fresh in-memory one, never
    Firestore."""
    monkeypatch.setattr(
        "archivist.quota.FirestoreUsageStore", lambda project=None: FakeUsageStore()
    )
