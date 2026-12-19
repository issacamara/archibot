"""deploy-dev.yml live path, offline.

Runs the workflow's real run blocks in step order with stub gcloud, terraform and
docker (real jq and scripts/deploy_dev.py). Blocks are parsed from the YAML, so a
change in workflow behaviour fails these tests. Only a real run (issue 24) can
verify GCP itself.
"""

import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parent.parent
STUBS = Path(__file__).parent / "deploy_stubs"
WORKFLOW = ROOT / ".github/workflows/deploy-dev.yml"
REPO = "europe-west1-docker.pkg.dev/dev-archivist/archivist/archivist"
PLACEHOLDER = "us-docker.pkg.dev/cloudrun/container/hello"
PREV = "archivist-00001-aaa"
NEW = "archivist-00002-bbb"
VARS = {
    "DEV_GCP_WIF_PROVIDER": "projects/1/locations/global/workloadIdentityPools/p",
    "DEV_GCP_DEPLOYER_SA": "deployer@dev-archivist.iam.gserviceaccount.com",
    "DEV_GCP_PROJECT_ID": "dev-archivist",
    "DEV_OWNER_EMAIL": "owner@example.com",
    "DEV_IAP_OAUTH_CLIENT_ID": "123-abc.apps.googleusercontent.com",
    "DEV_SECRETS_READY": "true",
    "DEV_TF_EXTRA_VARS": "",
}
PY_STUB = f"""#!{sys.executable}
import json, os, runpy, sys
args = sys.argv[1:]
if "smoke" in args and args[0].endswith("deploy_dev.py"):
    sys.path.insert(0, os.environ["SIM_REPO_ROOT"])
    from scripts import deploy_dev as d
    sc = json.load(open(os.environ["SIM_STATE"] + "/scenario.json"))
    routes = sc["routes"]
    unauth = sc.get("unauth", [302, "", "accounts.google.com"])
    d.http_fetch = lambda base, token: (
        lambda m, p, b, auth=True: tuple(routes[p]) if auth else tuple(unauth))
    open(os.environ["SIM_CALLS"], "a").write("smoke token=%s flag=%s\\n" % (
        bool(os.environ.get("SMOKE_TOKEN")), "--first-deploy" in args))
    sys.argv = ["deploy_dev.py"] + args[1:]
    sys.exit(d.main())
sys.argv = args
sys.path.insert(0, os.path.dirname(os.path.abspath(args[0])))
runpy.run_path(args[0], run_name="__main__")
"""
OK_ROUTES = {
    "/": [200, "text/html", '<div id="root"></div>'],
    "/health": [
        200,
        "application/json",
        '{"status":"ok","index_version":"v1","build":"x"}',
    ],
    "/api/entries": [200, "application/json", "[]"],
    "/api/ask": [200, "application/json", '{"status":"no_passage"}'],
}
FIRST_ROUTES = {
    **OK_ROUTES,
    "/health": [503, "application/json", "{}"],
    "/api/ask": [503, "application/json", '{"error":"not_ready"}'],
}

pytestmark = pytest.mark.skipif(shutil.which("jq") is None, reason="jq not installed")


def _expr(text, vars_, ctx):
    def one(e):
        if mm := re.fullmatch(r"vars\.(\w+)", e):
            return vars_.get(mm.group(1), "")
        if mm := re.fullmatch(r"env\.(\w+)", e):
            return ctx["env"].get(mm.group(1), "")
        if mm := re.fullmatch(r"inputs\.(\w+)", e):
            return ctx.get("inputs", {}).get(mm.group(1), "")
        if mm := re.fullmatch(r"steps\.(\w+)\.(outputs|outcome)(?:\.(\w+))?", e):
            sid, kind, name = mm.groups()
            st = ctx["steps"].get(sid)
            if kind == "outcome":
                return st["outcome"] if st else ""
            return (st or {}).get("outputs", {}).get(name, "")
        raise AssertionError("unsupported expression " + e)

    def rep(m):  # "a || b" yields the first non-empty operand, like Actions
        parts = [one(x.strip()) for x in m.group(1).split("||")]
        return next((x for x in parts if x), "")

    return re.sub(r"\$\{\{(.*?)\}\}", rep, str(text))


def _cond(expr, ctx, failed, ref):
    if expr is None:
        return not failed
    py = expr.strip()
    status_aware = "failure()" in py or "always()" in py
    py = re.sub(
        r"steps\.(\w+)\.outputs\.(\w+)",
        lambda m: repr(
            ctx["steps"].get(m.group(1), {}).get("outputs", {}).get(m.group(2), "")
        ),
        py,
    )
    py = re.sub(
        r"steps\.(\w+)\.outcome",
        lambda m: repr(ctx["steps"].get(m.group(1), {}).get("outcome", "skipped")),
        py,
    )
    py = re.sub(r"env\.(\w+)", lambda m: repr(ctx["env"].get(m.group(1), "")), py)
    py = py.replace("github.ref", repr(ref))
    py = py.replace("failure()", str(failed)).replace("always()", "True")
    py = py.replace("&&", " and ").replace("||", " or ")
    r = bool(eval(py))  # noqa: S307 (expressions come from our own workflow file)
    return r if status_aware else r and not failed


def run_workflow(tmp_path, **sc):
    job = yaml.safe_load(WORKFLOW.read_text())["jobs"]["deploy"]
    runner_temp, state, bindir, ws = (
        tmp_path / n for n in ("rt", "state", "bin", "ws")
    )
    for d in (runner_temp, state, bindir):
        d.mkdir(parents=True)
    (ws / "infra/app").parent.mkdir(parents=True)
    shutil.copytree(
        ROOT / "scripts", ws / "scripts", ignore=shutil.ignore_patterns("__pycache__")
    )
    shutil.copytree(ROOT / "infra/app/env", ws / "infra/app/env")
    for n in ("gcloud", "terraform", "docker"):
        shutil.copy(STUBS / n, bindir / n)
    (bindir / "python3").write_text(PY_STUB)
    for f in bindir.iterdir():
        f.chmod(0o755)
    calls, summary = tmp_path / "calls.log", tmp_path / "summary.md"
    calls.write_text("")
    summary.write_text("")

    serving = sc.get("serving", PLACEHOLDER)
    ours = REPO + "@sha256:" + "c" * 64
    svc = {
        "spec": {
            "template": {
                "spec": {
                    "containers": [{"image": sc.get("template", serving), "env": []}]
                }
            }
        },
        "status": {
            "latestCreatedRevisionName": PREV,
            "traffic": [{"revisionName": PREV, "percent": 100, "latestRevision": True}],
        },
        "revision_images": {PREV: serving if serving != "ours" else ours},
    }
    if sc.get("template") == "ours":
        svc["spec"]["template"]["spec"]["containers"][0]["image"] = ours
    if serving == "ours":
        svc["spec"]["template"]["spec"]["containers"][0]["image"] = ours
    (state / "service.json").write_text(json.dumps(svc))
    scenario = {"routes": OK_ROUTES, **sc}
    (state / "scenario.json").write_text(json.dumps(scenario))
    if "plan" in sc:
        (state / "plan.json").write_text(json.dumps(sc["plan"]))

    vars_ = {**VARS, **sc.get("vars", {})}
    for k in sc.get("unset", []):
        vars_.pop(k, None)
    ctx = {"steps": {}, "env": {}}
    jobenv = {k: _expr(v, vars_, ctx) for k, v in job["env"].items()}
    ctx["env"] = jobenv
    ref = sc.get("ref", "refs/heads/development")
    result = {"ran": [], "failed": False}
    if not _cond(job.get("if"), ctx, False, ref):
        result["skipped_job"] = True
        return result
    failed = False
    for i, step in enumerate(job["steps"]):
        name = step.get("name") or step["uses"].split("@")[0]
        sid = step.get("id")
        if not _cond(step.get("if"), ctx, failed, ref):
            if sid:
                ctx["steps"][sid] = {"outcome": "skipped", "outputs": {}}
            continue
        out = tmp_path / f"out-{i}"
        out.write_text("")
        outputs, rc = {}, 0
        if "uses" in step:
            with_ = step.get("with", {})
            if with_.get("token_format") == "id_token":
                rc = 1 if sc.get("fail_idtoken") else 0
                outputs["id_token"] = "FAKE.ID.TOKEN"  # noqa: S105
        else:
            env = {**os.environ, "PATH": f"{bindir}:{os.environ['PATH']}", **jobenv}
            env.update(
                {k: _expr(v, vars_, ctx) for k, v in (step.get("env") or {}).items()}
            )
            env.update(
                RUNNER_TEMP=str(runner_temp),
                GITHUB_OUTPUT=str(out),
                GITHUB_STEP_SUMMARY=str(summary),
                GITHUB_WORKSPACE=str(ws),
                GITHUB_SHA="0123456789abcdef0123456789abcdef01234567",
                SIM_STATE=str(state),
                SIM_CALLS=str(calls),
                SIM_REPO_ROOT=str(ROOT),
            )
            cwd = ws / step.get("working-directory", ".")
            p = subprocess.run(  # noqa: S603
                [shutil.which("bash"), "-e", "-c", step["run"]],
                cwd=cwd,
                env=env,
                capture_output=True,
                text=True,
            )
            rc = p.returncode
            result.setdefault("output", {})[name] = p.stdout + p.stderr
        for line in out.read_text().splitlines():
            k, _, v = line.partition("=")
            outputs[k] = v
        result["ran"].append((name, rc))
        ctx["steps"][sid or f"_{i}"] = {
            "outcome": "failure" if rc else "success",
            "outputs": outputs,
        }
        failed = failed or bool(rc)
    result["failed"] = failed
    result["calls"] = calls.read_text()
    result["traffic"] = json.loads((state / "service.json").read_text())["status"][
        "traffic"
    ]
    result["summary"] = summary.read_text()
    result["steps"] = ctx["steps"]
    return result


def serving_revision(r):
    return max(r["traffic"], key=lambda t: t["percent"])["revisionName"]


def ran(r, name):
    return any(n.startswith(name) for n, _ in r["ran"])


def assert_pin_precedes_no_traffic_deploy(calls):
    """L3: traffic is pinned to the serving revision BEFORE the --no-traffic deploy."""
    lines = calls.splitlines()
    pins = [
        i
        for i, x in enumerate(lines)
        if x.startswith("gcloud run services update-traffic")
        and f"--to-revisions={PREV}=100" in x
    ]
    deploy = [i for i, x in enumerate(lines) if x.startswith("gcloud run deploy ")]
    assert pins and deploy and pins[0] < deploy[0], lines


def test_success_shifts_traffic_and_records_summary(tmp_path):
    r = run_workflow(tmp_path, serving=REPO + "@sha256:" + "d" * 64)
    assert not r["failed"]
    assert serving_revision(r) == NEW
    assert "flag=False" in r["calls"] and "token=True" in r["calls"]
    assert (
        "run jobs update archivist-ingest --image " + REPO + "@sha256:" + "a" * 64
        in r["calls"]
    )
    assert "-backend-config=env/dev.backend.hcl" in r["calls"]
    for needle in (
        "a" * 64,
        NEW,
        PREV,
        "| Drift check exit code | 0 |",
        "| Traffic shift | success |",
    ):
        assert needle in r["summary"]
    assert r["steps"]["candidate"]["outputs"]["revision"] == NEW
    assert_pin_precedes_no_traffic_deploy(r["calls"])


def test_verified_tag_is_added_only_after_the_shift_succeeded(tmp_path):
    r = run_workflow(tmp_path, serving=REPO + "@sha256:" + "d" * 64)
    lines = r["calls"].splitlines()
    sha = "0123456789abcdef0123456789abcdef01234567"
    digest = "sha256:" + "a" * 64
    tag = f"gcloud artifacts docker tags add {REPO}@{digest} {REPO}:verified-{sha}"
    shift = f"--to-revisions={NEW}=100"
    assert tag in lines
    assert lines.index(tag) > max(i for i, x in enumerate(lines) if shift in x)
    assert lines.index(tag) < min(
        i for i, x in enumerate(lines) if "run jobs update" in x
    )
    # a failing tag step rolls traffic back BEFORE the ingest job image changes
    r = run_workflow(
        tmp_path / "f", fail="verified", serving=REPO + "@sha256:" + "d" * 64
    )
    assert r["failed"] and ran(r, "Roll back") and serving_revision(r) == PREV
    assert "jobs update" not in r["calls"] and not ran(r, "Update the ingest")


def test_first_deploy_503_accepted_only_for_placeholder_serving_revision(tmp_path):
    r = run_workflow(tmp_path, routes=FIRST_ROUTES)
    assert not r["failed"] and serving_revision(r) == NEW and "flag=True" in r["calls"]
    r = run_workflow(tmp_path / "strict", routes=FIRST_ROUTES, serving="ours")
    assert r["failed"] and not ran(r, "Shift") and serving_revision(r) == PREV
    assert "flag=False" in r["calls"]


def test_failed_first_attempt_can_be_retried(tmp_path):
    # Template holds our candidate image; the serving revision is the placeholder.
    r = run_workflow(tmp_path, routes=FIRST_ROUTES, template="ours")
    assert not r["failed"] and "flag=True" in r["calls"] and serving_revision(r) == NEW


@pytest.mark.parametrize(
    "sc",
    [
        {"routes": {**OK_ROUTES, "/api/entries": [500, "application/json", "{}"]}},
        {"routes": {k: [302, "", "accounts.google.com"] for k in OK_ROUTES}},
        {"fail_idtoken": True},
        {"unauth": [200, "text/html", '<div id="root">']},
    ],
)
def test_smoke_failure_skips_shift_and_keeps_previous_revision(tmp_path, sc):
    r = run_workflow(tmp_path, serving=REPO + "@sha256:" + "d" * 64, **sc)
    assert r["failed"] and not ran(r, "Shift") and not ran(r, "Roll back")
    assert serving_revision(r) == PREV
    assert "jobs update" not in r["calls"] and "tags add" not in r["calls"]
    assert "| Traffic shift | skipped |" in r["summary"]


def test_shift_failure_rolls_back_to_previous_revision(tmp_path):
    r = run_workflow(tmp_path, fail="jobs", serving=REPO + "@sha256:" + "d" * 64)
    assert r["failed"] and ran(r, "Roll back")
    assert serving_revision(r) == PREV and "tags add" in r["calls"]  # stays verified
    r = run_workflow(
        tmp_path / "b", fail="shift_first", serving=REPO + "@sha256:" + "d" * 64
    )
    assert r["failed"] and ran(r, "Roll back") and serving_revision(r) == PREV


@pytest.mark.parametrize(
    "rtype", ["google_firestore_database", "google_storage_bucket"]
)
def test_destroy_guard_blocks_apply(tmp_path, rtype):
    plan = {
        "resource_changes": [
            {
                "address": rtype + ".x",
                "type": rtype,
                "change": {"actions": ["delete", "create"]},
            }
        ]
    }
    r = run_workflow(tmp_path, plan=plan)
    assert (
        r["failed"]
        and not ran(r, "Terraform apply")
        and "terraform apply" not in r["calls"]
    )
    assert not ran(r, "Build")


@pytest.mark.parametrize(
    "vars_",
    [
        {"DEV_SECRETS_READY": "false"},
        {"DEV_SECRETS_READY": ""},
        {"DEV_IAP_OAUTH_CLIENT_ID": ""},
    ],
)
def test_staged_apply_only_without_secrets_or_client_id(tmp_path, vars_):
    r = run_workflow(tmp_path, vars=vars_)
    assert not r["failed"] and ran(r, "Terraform apply")
    assert (
        not ran(r, "Build")
        and "docker" not in r["calls"]
        and "run deploy" not in r["calls"]
    )
    assert "apply only" in r["output"]["Check configuration"]


def test_unset_variables_skip_everything_with_warning(tmp_path):
    r = run_workflow(tmp_path, unset=["DEV_GCP_DEPLOYER_SA"])
    assert not r["failed"] and r["calls"] == ""
    assert "::warning title=Deploy dev skipped" in r["output"]["Check configuration"]
    assert "SKIPPED" in r["summary"] and "GCP_DEPLOYER_SA" in r["summary"]


def test_other_branch_skips_job(tmp_path):
    assert run_workflow(tmp_path, ref="refs/heads/feature")["skipped_job"]


def test_plan_uses_secrets_ready_from_variable(tmp_path):
    run_workflow(tmp_path, vars={"DEV_TF_EXTRA_VARS": '{"primary_model_id":"m1"}'})
    seen = json.loads((tmp_path / "state/tfvars_seen.json").read_text())
    assert seen["secrets_ready"] is True and seen["primary_model_id"] == "m1"
    assert seen["environment"] == "dev" and seen["project_id"] == "dev-archivist"


def test_candidate_gets_terraform_env_and_secrets_before_smoke(tmp_path):
    rt = {
        "env": {"ASK_TOP_K": "8", "ALLOWED_PRINCIPALS": "o@x.com,d@y.com"},
        "secrets": {"OPENROUTER_API_KEY": "openrouter-api-key"},
    }
    r = run_workflow(tmp_path, runtime=rt)
    assert not r["failed"] and serving_revision(r) == NEW
    assert "--set-secrets OPENROUTER_API_KEY=openrouter-api-key:latest" in r["calls"]
    assert "--env-vars-file" in r["calls"] and "--clear-secrets" not in r["calls"]
    r = run_workflow(tmp_path / "off")  # secrets_ready false: references cleared
    assert not r["failed"] and "--clear-secrets" in r["calls"]


def test_env_mismatch_fails_before_smoke_and_moves_no_traffic(tmp_path):
    r = run_workflow(
        tmp_path, env_drop="ASK_TOP_K", serving=REPO + "@sha256:" + "d" * 64
    )
    assert r["failed"] and ran(r, "Candidate environment matches Terraform")
    assert not ran(r, "Smoke") and not ran(r, "Shift") and serving_revision(r) == PREV
    assert "jobs update" not in r["calls"]
