"""Run the production ASGI app on a loopback socket with deterministic models."""

import json
import os
import socket
import threading
import time
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import pytest
import uvicorn

from archivist.api import Settings, create_app
from archivist.catalog import Catalog
from archivist.models import ModelClient
from tests.fake_docstore import FakeDocStore
from tests.fakes import (
    EMBED,
    FALLBACK,
    PRIMARY,
    FakeCatalogStore,
    FakeClock,
    FakePreferenceStore,
    FakeTransport,
)
from tests.index.test_retrieval import make_store, unit
from tests.runs.engine_env import FakeQueue
from tests.runs.test_judging import V1

OWNER = "owner@example.com"
CITED = {
    "status": "answered_full",
    "answer": "A grounded answer.",
    "chunk_ids": ["c00000"],
}


class Listing:
    """OpenRouter listing stub: a payload, or None for an unreachable provider."""

    def __init__(self, payload):
        self.payload = payload

    def __call__(self, url, timeout):
        if self.payload is None:
            raise OSError("provider unreachable")
        return self.payload


@pytest.fixture
def catalog_listing():
    """Override per module to expose models; by default the catalog is unavailable
    (no model controls), so the Ask journeys never reach the real OpenRouter."""
    return None


@pytest.fixture
def live(monkeypatch, catalog_listing):
    assert os.environ.get("FIRESTORE_EMULATOR_HOST"), "Start the Firestore emulator"
    assert Path("web/dist/index.html").is_file(), "Build the web UI before running E2E"
    from google.cloud import firestore

    project = f"archivist-e2e-{uuid4().hex[:12]}"
    monkeypatch.setenv("GOOGLE_CLOUD_PROJECT", project)
    db = firestore.Client(project=project)
    entries = db.collection("entries")
    clock = FakeClock()
    transport = FakeTransport({EMBED: [[unit(0)]], PRIMARY: [json.dumps(CITED)]})
    preferences = FakePreferenceStore()
    queue = FakeQueue()  # runs stay queued: no worker, so no provider calls
    docs = FakeDocStore()
    app = create_app(
        Settings(frozenset({OWNER})),
        store=make_store([unit(0)]),
        embedding_model=EMBED,
        embedding_dims=4,
        model_client=ModelClient(transport, PRIMARY, FALLBACK, EMBED, now=clock),
        catalog=Catalog(FakeCatalogStore(), Listing(catalog_listing), clock),
        preference_store=preferences,
        doc_store=docs,
        task_queue=queue,
        current_index=lambda: V1,
    )
    config = uvicorn.Config(app, host="127.0.0.1", log_level="warning")
    server = uvicorn.Server(config)
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        thread = threading.Thread(target=server.run, kwargs={"sockets": [sock]})
        thread.start()
        try:
            deadline = time.monotonic() + 10
            while not server.started:
                assert thread.is_alive() and time.monotonic() < deadline, (
                    "ASGI startup failed"
                )
                time.sleep(0.02)
            yield SimpleNamespace(
                url=f"http://127.0.0.1:{sock.getsockname()[1]}",
                entries=entries,
                transport=transport,
                clock=clock,
                usage=app.state.usage,
                preferences=preferences,
                queue=queue,
                docs=docs,
            )
        finally:
            server.should_exit = True
            thread.join(timeout=10)
            db.close()
            assert not thread.is_alive(), "ASGI server did not stop"


@pytest.fixture
def ui(page, live):
    page.set_extra_http_headers(
        {"X-Goog-Authenticated-User-Email": f"accounts.google.com:{OWNER}"}
    )
    page.add_init_script(path="web/node_modules/axe-core/axe.min.js")
    page.goto(live.url)
    return page
