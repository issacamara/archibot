"""Private worker HTTP surface and the Cloud Tasks client (issue #96)."""

import base64
import json
from datetime import UTC, datetime

import pytest
from fastapi.testclient import TestClient

from archivist.cloudtasks import CloudTasksQueue, TaskQueueError
from archivist.engine import RECONCILE_PATH, STAGE_PATH
from archivist.worker_app import WorkerSettings, create_app, google_oidc_verifier
from tests.runs.engine_env import Env

GOOD = {"authorization": "Bearer queue-token"}


def client(env, verify=lambda t: t == "queue-token"):
    return TestClient(create_app(env.engine, verify), raise_server_exceptions=False)


def body(env, **over):
    base = {"run_id": env.rid, "item_id": "Q01", "stage": "answer", "revision": 1}
    return {**base, **over}


def test_only_the_queue_identity_may_call_the_worker():
    env = Env(ids=("Q01",))
    env.start_dispatch()
    c = client(env)
    assert c.post(STAGE_PATH, json=body(env)).status_code == 401
    r = c.post(STAGE_PATH, json=body(env), headers={"authorization": "Bearer other"})
    assert r.status_code == 403
    assert c.post(RECONCILE_PATH).status_code == 401
    assert (
        c.post(RECONCILE_PATH, headers={"authorization": "Bearer x"}).status_code == 403
    )
    assert env.transport.calls == []  # nothing ran for an unauthenticated caller
    assert c.get("/health").status_code == 200


def test_stage_delivery_acknowledges_with_204_and_runs_the_stage():
    env = Env(ids=("Q01",))
    env.start_dispatch()
    c = client(env)
    r = c.post(STAGE_PATH, json=body(env), headers=GOOD)
    assert r.status_code == 204 and r.content == b""
    assert env.item()["stage"] == "judge"
    # duplicate and stale deliveries: 204 and no new call
    calls = len(env.transport.calls)
    assert c.post(STAGE_PATH, json=body(env), headers=GOOD).status_code == 204
    assert (
        c.post(STAGE_PATH, json=body(env, revision=9), headers=GOOD).status_code == 204
    )
    assert len(env.transport.calls) == calls


def test_busy_or_early_work_and_failures_ask_for_a_retry():
    env = Env(ids=("Q01",))
    env.start_dispatch()
    env.t = datetime(2026, 12, 1, 0, 0, tzinfo=UTC)
    run = env.raw()
    run["intent"]["not_before"] = "2026-12-02T00:00:00.000000Z"
    env.docs.docs[("evaluation_runs", env.rid)] = run  # an early wake-up delivery
    c = client(env)
    r = c.post(STAGE_PATH, json=body(env), headers=GOOD)
    assert r.status_code == 503 and r.headers["retry-after"]
    env.engine.handle_stage = lambda *a: (_ for _ in ()).throw(RuntimeError("x"))
    assert c.post(STAGE_PATH, json=body(env), headers=GOOD).status_code == 503


@pytest.mark.parametrize(
    "bad",
    [
        {"stage": "complete"},
        {"revision": 0},
        {"extra": 1},
        {"run_id": ""},
    ],
)
def test_malformed_tasks_are_rejected(bad):
    env = Env(ids=("Q01",))
    env.start_dispatch()
    r = client(env).post(STAGE_PATH, json=body(env, **bad), headers=GOOD)
    assert r.status_code == 422 and env.transport.calls == []


def test_reconcile_endpoint_runs_reconciliation():
    env = Env(ids=("Q01",))
    r = client(env).post(RECONCILE_PATH, headers=GOOD)
    assert r.status_code == 204
    assert ("evaluation_worker", "heartbeat") in env.docs.docs
    env.queue.fail = True
    env.engine._scheduled_slot = 0
    assert client(env).post(RECONCILE_PATH, headers=GOOD).status_code == 503


def test_the_app_starts_without_configuration_and_fails_closed():
    app = create_app()
    c = TestClient(app, raise_server_exceptions=False)
    assert c.get("/health").status_code == 200
    r = c.post(STAGE_PATH, json={}, headers=GOOD)
    assert r.status_code in (401, 403)


BODY = {"run_id": "r", "item_id": "Q01", "stage": "answer", "revision": 1}


@pytest.mark.parametrize("path", [STAGE_PATH, RECONCILE_PATH])
def test_unconfigured_worker_answers_401_without_a_token_never_500(path):
    """CI's rejected-call check relies on this: no token is 401 even with no
    configuration or credentials, not a crash."""
    c = TestClient(create_app(), raise_server_exceptions=False)
    for headers in ({}, {"authorization": "Basic abc"}, {"authorization": "Bearer "}):
        assert c.post(path, json=BODY, headers=headers).status_code == 401


@pytest.mark.parametrize("path", [STAGE_PATH, RECONCILE_PATH])
def test_unconfigured_worker_with_a_bearer_token_fails_closed_never_500(
    path, monkeypatch
):
    for v in ("WORKER_URL", "TASKS_SERVICE_ACCOUNT", "ALLOWED_PRINCIPALS"):
        monkeypatch.delenv(v, raising=False)
    c = TestClient(create_app(), raise_server_exceptions=False)
    r = c.post(path, json=BODY, headers={"authorization": "Bearer junk-token"})
    assert r.status_code in (401, 403)
    assert c.post(path, json=BODY).status_code == 401


def test_authentication_runs_before_body_validation():
    c = client(Env(ids=("Q01",)))
    for bad in ({"nope": 1}, {}):
        assert c.post(STAGE_PATH, json=bad).status_code == 401
        r = c.post(STAGE_PATH, json=bad, headers={"authorization": "Bearer other"})
        assert r.status_code == 403
    r = c.post(STAGE_PATH, content=b"not json", headers=GOOD)
    assert r.status_code == 422


def test_a_slow_stage_does_not_block_the_event_loop():
    import asyncio
    import time

    import httpx

    class SlowEngine:
        def handle_stage(self, *a):
            time.sleep(1.0)
            return "ack"

    app = create_app(SlowEngine(), lambda t: t == "queue-token")

    async def go():
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://w") as c:
            slow = asyncio.create_task(c.post(STAGE_PATH, json=BODY, headers=GOOD))
            await asyncio.sleep(0.2)  # the stage is now running
            t0 = time.monotonic()
            r = await c.get("/health")
            health_s = time.monotonic() - t0
            assert r.status_code == 200
            assert not slow.done()
            assert (await slow).status_code == 204
            return health_s

    assert asyncio.run(go()) < 0.5


def test_a_verifier_transport_error_fails_closed_never_500():
    def boom(token):
        raise OSError("transport down")

    c = TestClient(create_app(verify=boom), raise_server_exceptions=False)
    for path in (STAGE_PATH, RECONCILE_PATH):
        r = c.post(path, json=BODY, headers=GOOD)
        assert r.status_code == 503


@pytest.mark.parametrize("path", [STAGE_PATH, RECONCILE_PATH])
def test_the_token_is_checked_before_the_engine_is_built(path, monkeypatch):
    built = []
    monkeypatch.setattr(
        "archivist.worker_app.build_engine", lambda s: built.append(s) or None
    )
    settings = WorkerSettings(
        owner="o@example.com",
        audience="https://w",
        tasks_service_account="t@p.iam.gserviceaccount.com",
        project="p",
        location="l",
        queue="q",
        bucket="b",
    )
    app = create_app(verify=lambda t: t == "queue-token", settings=settings)
    c = TestClient(app, raise_server_exceptions=False)
    assert c.post(path, json=BODY).status_code == 401
    wrong = {"authorization": "Bearer other-principal"}
    assert c.post(path, json=BODY, headers=wrong).status_code == 403
    assert built == []


def test_oidc_verifier_requires_the_queue_service_account(monkeypatch):
    from google.oauth2 import id_token

    claims = {"email": "tasks@p.iam.gserviceaccount.com", "email_verified": True}
    monkeypatch.setattr(id_token, "verify_oauth2_token", lambda t, r, audience: claims)
    verify = google_oidc_verifier("https://w", "Tasks@p.iam.gserviceaccount.com")
    assert verify("t") is True
    claims["email_verified"] = False
    assert verify("t") is False
    claims.update(email_verified=True, email="evil@p.iam.gserviceaccount.com")
    assert verify("t") is False

    def bad(*a, **k):
        raise ValueError("bad signature")

    monkeypatch.setattr(id_token, "verify_oauth2_token", bad)
    assert verify("t") is False


def test_worker_settings_need_every_value_and_one_human_owner():
    env = {
        "WORKER_URL": "https://w",
        "TASKS_SERVICE_ACCOUNT": "t@p.iam.gserviceaccount.com",
        "GOOGLE_CLOUD_PROJECT": "p",
        "TASKS_LOCATION": "us-central1",
        "TASKS_QUEUE": "q",
        "CORPUS_BUCKET": "b",
        "ALLOWED_PRINCIPALS": "Me@Example.com, deploy@p.iam.gserviceaccount.com",
    }
    assert WorkerSettings.from_env(env).owner == "me@example.com"
    for drop in ("WORKER_URL", "TASKS_QUEUE", "ALLOWED_PRINCIPALS"):
        with pytest.raises(RuntimeError, match=drop):
            WorkerSettings.from_env({k: v for k, v in env.items() if k != drop})
    two = {**env, "ALLOWED_PRINCIPALS": "a@x.com,b@x.com"}
    with pytest.raises(RuntimeError):
        WorkerSettings.from_env(two)


# Cloud Tasks client ------------------------------


class Resp:
    def __init__(self, status):
        self.status_code = status


class Session:
    def __init__(self, status=200):
        self.status, self.posts = status, []

    def post(self, url, json, timeout):
        self.posts.append((url, json, timeout))
        return Resp(self.status)


def queue(session):
    return CloudTasksQueue(
        "proj",
        "us-central1",
        "evals",
        "https://worker.run.app/",
        "tasks@p.iam",
        session,
    )


def test_cloud_tasks_request_carries_oidc_name_schedule_and_payload():
    s = Session()
    when = datetime(2026, 12, 2, 0, 0, 5, tzinfo=UTC)
    queue(s).enqueue("eval-r-2", STAGE_PATH, {"run_id": "r"}, when)
    url, req, _ = s.posts[0]
    parent = "projects/proj/locations/us-central1/queues/evals"
    assert url == f"https://cloudtasks.googleapis.com/v2/{parent}/tasks"
    task = req["task"]
    assert task["name"] == f"{parent}/tasks/eval-r-2"
    assert task["scheduleTime"] == "2026-12-02T00:00:05Z"
    http = task["httpRequest"]
    assert http["url"] == "https://worker.run.app" + STAGE_PATH
    assert http["oidcToken"] == {
        "serviceAccountEmail": "tasks@p.iam",
        "audience": "https://worker.run.app",
    }
    assert json.loads(base64.b64decode(http["body"])) == {"run_id": "r"}


def test_dispatch_deadline_sits_between_the_cloud_run_timeout_and_the_lease():
    from archivist import engine

    s = Session()
    queue(s).enqueue("n", STAGE_PATH, {})
    deadline = int(s.posts[0][1]["task"]["dispatchDeadline"].rstrip("s"))
    assert 540 < deadline < engine.LEASE_TTL_S


def test_cloud_tasks_treats_an_existing_name_as_created_and_raises_otherwise():
    queue(Session(409)).enqueue("n", STAGE_PATH, {})
    with pytest.raises(TaskQueueError):
        queue(Session(503)).enqueue("n", STAGE_PATH, {})
    s = Session()
    queue(s).enqueue("n", STAGE_PATH, {})
    assert "scheduleTime" not in s.posts[0][1]["task"]
