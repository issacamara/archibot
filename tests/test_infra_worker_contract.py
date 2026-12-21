"""Static checks that tie infra/app to the worker code (issue #101).

Terraform cannot import Python, so engine constants and the worker contract are
compared with the HCL here (no Terraform binary needed). terraform test covers plan
behaviour in CI (infra/app/tests/worker.tftest.hcl).
"""

import re
from pathlib import Path

from archivist import engine, quota, worker_app
from archivist.cloudtasks import CloudTasksQueue

INFRA = Path(__file__).resolve().parent.parent / "infra/app"
VARS = (INFRA / "variables.tf").read_text()
MAIN = (INFRA / "main.tf").read_text()
WORKER = (INFRA / "worker.tf").read_text()


def default(name):
    block = re.search(rf'variable "{name}" \{{(.*?)\n\}}', VARS, re.S).group(1)
    return float(re.search(r"default\s*=\s*([0-9.]+)", block).group(1))


def test_lease_ttl_variable_equals_engine_constant():
    assert default("evaluation_lease_ttl_seconds") == engine.LEASE_TTL_S


def test_default_timing_respects_the_lease():
    lease = engine.LEASE_TTL_S
    assert default("worker_request_timeout_seconds") < lease
    assert default("tasks_retry_min_backoff_seconds") > lease
    assert default("tasks_retry_max_backoff_seconds") >= default(
        "tasks_retry_min_backoff_seconds"
    )


def test_default_request_timeout_covers_a_full_answer():
    from archivist import stages

    assert default("worker_request_timeout_seconds") > stages.ANSWER_DEADLINE_S


def test_evaluation_limit_matches_the_code_default():
    assert default("evaluation_daily_limit") == quota.DEFAULT_EVALUATION_LIMIT
    assert default("ask_daily_limit") == quota.DEFAULT_TOTAL_LIMIT


def test_worker_env_names_are_the_ones_the_worker_reads():
    settings = {
        "WORKER_URL",
        "TASKS_SERVICE_ACCOUNT",
        "GOOGLE_CLOUD_PROJECT",
        "TASKS_LOCATION",
        "TASKS_QUEUE",
        "CORPUS_BUCKET",
        "ALLOWED_PRINCIPALS",
    }
    # the names WorkerSettings.from_env requires
    src = Path(worker_app.__file__).read_text()
    assert all(f'"{n}"' in src for n in settings)
    env_block = WORKER.split("worker_wiring = {")[1].split("}")[0]
    wired = set(re.findall(r"^\s*([A-Z_]+)\s*=", env_block, re.M))
    assert wired == {
        "WORKER_URL",
        "TASKS_SERVICE_ACCOUNT",
        "TASKS_LOCATION",
        "TASKS_QUEUE",
    }
    for n in (
        "ALLOWED_PRINCIPALS",
        "GOOGLE_CLOUD_PROJECT",
        "EVALUATION_DAILY_LIMIT",
        "ASK_DAILY_LIMIT",
    ):
        assert re.search(
            rf"^\s*{n}\s*=", WORKER.split("worker_env =")[1].split("})")[0], re.M
        )
    assert (
        "common_env" in WORKER.split("worker_env =")[1].split("\n")[0]
    )  # CORPUS_BUCKET and model ids


def test_queue_matches_the_client_contract():
    # one dispatch at a time; names are deterministic, a repeated create is a 409
    assert re.search(r"max_concurrent_dispatches\s*=\s*1", WORKER)
    assert "TASKS_QUEUE" in WORKER and 'queue_name  = "archivist-evaluation"' in WORKER
    assert hasattr(CloudTasksQueue, "enqueue")


def test_worker_is_private_with_one_oidc_invoker_and_no_public_member():
    assert 'ingress             = "INGRESS_TRAFFIC_INTERNAL_ONLY"' in WORKER
    block = WORKER.split('resource "google_cloud_run_v2_service" "worker"')[1].split(
        "\nresource "
    )[0]
    # IAP on Cloud Run is the BETA launch stage plus iap_enabled on the service; the
    # API service has both (positive control), the worker neither, and worker.tf
    # declares no IAP resource or IAP agent
    assert re.search(r"iap_enabled\s*=\s*true", MAIN)
    code = "\n".join(
        line for line in WORKER.splitlines() if not line.lstrip().startswith("#")
    )
    assert not re.search(r"iap", code, re.IGNORECASE)
    assert "launch_stage" not in block
    assert "min_instance_count = 0" in WORKER
    invokers = re.findall(
        r'resource "google_cloud_run_v2_service_iam_member" "(\w+)"', WORKER
    )
    assert invokers == ["worker_invoker"]
    block = WORKER.split('"worker_invoker"')[1].split("\n}")[0]
    assert (
        "google_service_account.tasks.email" in block
        and 'role     = "roles/run.invoker"' in block
    )
    for text in (WORKER, MAIN):
        code = re.sub(r"#.*", "", text)
        assert "allUsers" not in code and "allAuthenticatedUsers" not in code
        assert "invoker_iam_disabled" not in code


def test_ingest_gets_least_privilege_datastore_access_only_on_the_default_database():
    block = WORKER.split('"ingest_firestore"')[1].split("\n}")[0]
    assert 'role    = "roles/datastore.user"' in block
    assert "google_service_account.ingest.email" in block
    assert "databases/(default)" in block
    assert "datastore.owner" not in WORKER


def test_heartbeat_alert_watches_the_reconcile_path():
    assert engine.RECONCILE_PATH in WORKER
    assert "condition_absent" in WORKER
    assert engine.RECONCILE_EVERY_S == 300  # alert threshold (20 min) is four slots
    assert default("heartbeat_stale_minutes") * 60 >= 3 * engine.RECONCILE_EVERY_S


def test_ci_worker_rejection_check_accepts_only_denied_statuses():
    ci = (INFRA.parent.parent / ".github/workflows/ci.yml").read_text()
    step = ci.split("Worker image check")[1].split("\n  security:")[0]
    assert "401|403)" in step
    assert (
        "404" not in step.split("without a token")[1]
    )  # 404 would mask a wrong app or command
    assert "-ge 400" not in step
