"""Worker rollout checks and workflow structure (issue #101)."""

import json
import re
from pathlib import Path

import pytest
import yaml

from archivist import engine
from scripts import deploy_worker as w

ROOT = Path(__file__).resolve().parent.parent
TASKS = "archivist-tasks@dev-archivist.iam.gserviceaccount.com"


def service(**over):
    s = {
        "metadata": {"annotations": {"run.googleapis.com/ingress": "internal"}},
        "spec": {
            "template": {
                "metadata": {"annotations": {"autoscaling.knative.dev/maxScale": "1"}},
                "spec": {"timeoutSeconds": 540},
            }
        },
    }
    for path, value in over.items():
        node = s
        *head, last = path.split(".")
        for k in head:
            node = node.setdefault(k, {})
        node[last] = value
    return s


def test_lease_constant_matches_the_engine():
    assert w.LEASE_TTL_S == engine.LEASE_TTL_S


def test_private_service_passes():
    assert w.private_problems(service()) == []


@pytest.mark.parametrize(
    "over,needle",
    [
        ({"metadata.annotations": {"run.googleapis.com/ingress": "all"}}, "ingress"),
        (
            {
                "metadata.annotations": {
                    "run.googleapis.com/ingress": "internal",
                    "run.googleapis.com/iap-enabled": "true",
                }
            },
            "IAP",
        ),
        ({"spec.template.spec.timeoutSeconds": 600}, "timeout"),
        ({"spec.template.spec.timeoutSeconds": 900}, "timeout"),
        (
            {
                "spec.template.metadata.annotations": {
                    "autoscaling.knative.dev/minScale": "1",
                    "autoscaling.knative.dev/maxScale": "1",
                }
            },
            "minScale",
        ),
        (
            {
                "spec.template.metadata.annotations": {
                    "autoscaling.knative.dev/maxScale": "5"
                }
            },
            "maxScale",
        ),
    ],
)
def test_private_service_failures(over, needle):
    assert any(needle in p for p in w.private_problems(service(**over)))


def policy(*bindings):
    return {"bindings": [{"role": r, "members": m} for r, m in bindings]}


def test_only_the_queue_account_may_invoke():
    ok = policy(("roles/run.invoker", [f"serviceAccount:{TASKS}"]))
    assert w.invoker_problems(ok, TASKS) == []


@pytest.mark.parametrize(
    "bad",
    [
        policy(),
        policy(("roles/run.invoker", ["allUsers"])),
        policy(
            ("roles/run.invoker", [f"serviceAccount:{TASKS}", "allAuthenticatedUsers"])
        ),
        policy(
            ("roles/run.invoker", [f"serviceAccount:{TASKS}", "user:o@example.com"])
        ),
        policy(
            ("roles/run.invoker", [f"serviceAccount:{TASKS}"]),
            ("roles/run.viewer", ["allUsers"]),
        ),
    ],
)
def test_other_invokers_fail(bad):
    assert w.invoker_problems(bad, TASKS)


def test_command_contract():
    good = {
        "spec": {
            "containers": [
                {
                    "command": ["uvicorn"],
                    "args": [
                        "--factory",
                        "archivist.worker_app:create_app",
                        "--port",
                        "8080",
                    ],
                }
            ]
        }
    }
    assert w.command_problems(good) == []
    api = {"spec": {"containers": [{"command": [], "args": []}]}}
    assert len(w.command_problems(api)) == 2


def test_denied_accepts_only_denials(monkeypatch):
    class Resp:
        def __init__(self, status):
            self.status = status

    seen = []

    class Opener:
        def __init__(self, status):
            self.status = status

        def open(self, req, timeout):
            seen.append(
                (req.get_method(), req.full_url, req.get_header("Authorization"))
            )
            if self.status >= 400:
                import urllib.error

                raise urllib.error.HTTPError(req.full_url, self.status, "x", {}, None)
            return Resp(self.status)

    for status, ok in (
        (404, True),
        (403, True),
        (401, True),
        (200, False),
        (204, False),
        (503, False),
    ):
        monkeypatch.setattr(
            w.urllib.request, "build_opener", lambda *a, s=status: Opener(s)
        )
        assert (w.denied_problems("https://w.example") == []) is ok
    monkeypatch.setattr(w.urllib.request, "build_opener", lambda *a: Opener(403))
    seen.clear()
    assert w.denied_problems("https://w.example/", "TOKEN") == []
    assert len(seen) == 3 and all(a == "Bearer TOKEN" for _, _, a in seen)
    assert {u for _, u, _ in seen} == {
        "https://w.example/health",
        "https://w.example" + w.STAGE_PATH,
        "https://w.example" + w.RECONCILE_PATH,
    }


def test_cli_reports(tmp_path, capsys):
    f = tmp_path / "s.json"
    f.write_text(json.dumps(service()))
    assert w.main(["private", str(f)]) == 0
    f.write_text(json.dumps(service(**{"spec.template.spec.timeoutSeconds": 700})))
    assert w.main(["private", str(f)]) == 1
    assert w.main(["denied", "http://insecure.example"]) == 2
    assert "worker-private FAILED" in capsys.readouterr().out


@pytest.mark.parametrize("name", ["deploy-dev", "deploy-prod"])
def test_worker_job_structure(name):
    wf = yaml.safe_load((ROOT / f".github/workflows/{name}.yml").read_text())
    job = wf["jobs"]["worker"]
    assert job["needs"] == "deploy"
    assert job["permissions"] == {"contents": "read", "id-token": "write"}
    assert "needs.deploy.outputs.revision != ''" in job["if"]
    steps = job["steps"]
    for s in steps:
        if "uses" in s:
            assert len(s["uses"].split("@")[1]) == 40
        if "run" in s:
            assert "${{" not in s["run"], s.get("name")
            assert "continue-on-error" not in s
    names = [s.get("name", "") for s in steps]
    order = [
        "Record the serving worker revision",
        "Deploy the worker candidate",
        "Worker is private",
        "Denied calls",
        "Shift worker traffic",
        "Roll back the worker and the API",
    ]
    idx = [next(i for i, n in enumerate(names) if n.startswith(o)) for o in order]
    assert idx == sorted(idx)  # contract and denied calls precede the shift
    deploy = steps[idx[1]]["run"]
    assert "--no-traffic" in deploy and "--command=uvicorn" in deploy
    assert "--factory,archivist.worker_app:create_app" in deploy
    rollback = steps[idx[5]]
    assert rollback["if"] == "failure()"
    assert "$API_PREVIOUS" in rollback["run"] and "WORKER_PREVIOUS" in rollback["run"]
    assert ("verified-" in rollback["run"]) == (name == "deploy-dev")
    assert re.search(r"id_token_audience:", yaml.dump(steps))
