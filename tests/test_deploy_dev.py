"""deploy-dev.yml logic: guard, digest, revision, smoke, structure (issue 21)."""

import json
import re
from pathlib import Path

import pytest
import yaml

from scripts import deploy_dev as d

SHA = "sha256:" + "a" * 64
REG = "europe-west1-docker.pkg.dev/dev-archivist/archivist/archivist"
WORKFLOW = Path(".github/workflows/deploy-dev.yml")


def plan(*changes):
    return {
        "resource_changes": [
            {"address": f"{t}.x", "type": t, "change": {"actions": a}}
            for t, a in changes
        ]
    }


@pytest.mark.parametrize(
    "actions", [["delete"], ["delete", "create"], ["create", "delete"]]
)
@pytest.mark.parametrize("rtype", d.PROTECTED_TYPES)
def test_guard_blocks_destroy_and_replace_of_protected(rtype, actions):
    assert d.protected_destroys(plan((rtype, actions))) == [f"{rtype}.x"]


def test_guard_allows_other_changes_and_protected_updates():
    p = plan(
        ("google_storage_bucket", ["update"]),
        ("google_firestore_database", ["no-op"]),
        ("google_cloud_run_v2_service", ["delete", "create"]),
        ("google_storage_bucket", ["create"]),
    )
    assert d.protected_destroys(p) == []
    assert d.protected_destroys({}) == []


def test_guard_cli_exit_codes(tmp_path):
    bad, ok = tmp_path / "bad.json", tmp_path / "ok.json"
    bad.write_text(json.dumps(plan(("google_firestore_database", ["delete"]))))
    ok.write_text(json.dumps(plan(("google_cloud_run_v2_service", ["update"]))))
    assert d.main(["guard-plan", str(bad)]) == 1
    assert d.main(["guard-plan", str(ok)]) == 0


def test_parse_digest():
    assert d.parse_digest({"containerimage.digest": SHA}) == SHA
    for bad in (
        {},
        {"containerimage.digest": "sha256:abc"},
        {"containerimage.digest": "latest"},
    ):
        with pytest.raises(ValueError):
            d.parse_digest(bad)


def test_config_missing():
    full = dict.fromkeys(d.REQUIRED_VARS, "x")
    assert d.config_missing(full) == []
    assert d.config_missing({**full, "GCP_PROJECT_ID": ""}) == ["GCP_PROJECT_ID"]
    assert d.config_missing({}) == list(d.REQUIRED_VARS)


def service(image=REG + "@" + SHA, traffic=None, env=None):
    return {
        "spec": {
            "template": {"spec": {"containers": [{"image": image, "env": env or []}]}}
        },
        "status": {"traffic": traffic or []},
    }


def test_serving_revision_and_candidate_url():
    s = service(
        traffic=[
            {"revisionName": "archivist-00002", "percent": 100},
            {
                "revisionName": "archivist-00003",
                "tag": "cand-abc1234",
                "url": "https://cand---x.run.app",
            },
        ]
    )
    assert d.serving_revision(s) == "archivist-00002"
    assert d.candidate_url(s, "cand-abc1234") == "https://cand---x.run.app"
    with pytest.raises(ValueError):
        d.candidate_url(s, "cand-other")
    with pytest.raises(ValueError):
        d.serving_revision(service())


def revision(image):
    return {"spec": {"containers": [{"image": image}]}}


def test_first_deploy_is_decided_by_the_serving_revision_image():
    # Template is ours (failed first attempt); serving revision is the placeholder.
    assert d.is_first_deploy(d.revision_image(revision(d.PLACEHOLDER_IMAGE)), REG)
    # Serving revision from our registry: strict, whatever else is in the service.
    assert not d.is_first_deploy(d.revision_image(revision(REG + "@" + SHA)), REG)
    assert not d.is_first_deploy(REG + ":sha-abc", REG)


def test_first_deploy_cannot_be_spoofed_by_lookalike_images():
    for img in (REG + "x@" + SHA, "evil.example/" + REG + "@" + SHA, REG):
        assert d.is_first_deploy(img, REG)


def test_model_ids():
    env = [{"name": "PRIMARY_MODEL_ID", "value": "m1"}, {"name": "OTHER", "value": "z"}]
    assert d.model_ids(service(env=env)) == {"PRIMARY_MODEL_ID": "m1"}


# Smoke (AC-2): any failure makes the CLI exit 1, which fails the workflow.

HEALTH = (
    200,
    "application/json",
    json.dumps({"status": "ok", "index_version": "v1", "build": "abc"}),
)
HTML = (200, "text/html; charset=utf-8", '<div id="root"></div>')
ENTRIES = (200, "application/json", "[]")
ASK = (200, "application/json", json.dumps({"status": "no_passage"}))


def fetcher(**override):
    routes = {
        "/": HTML,
        "/health": HEALTH,
        "/api/entries": ENTRIES,
        "/api/ask": ASK,
        **override,
    }
    unauth = (302, "", d.GOOGLE_SIGNIN_HOST)

    def fetch(method, path, body, auth=True):
        return routes[path] if auth else unauth

    return fetch


def test_smoke_passes():
    assert d.smoke(fetcher(), False) == ([], [])


@pytest.mark.parametrize(
    "override",
    [
        {"/": (200, "text/html", "<html>sign in</html>")},
        {"/": (302, "text/html", "")},
        {"/health": (503, "application/json", "{}")},
        {"/health": (200, "application/json", json.dumps({"status": "ok"}))},
        {"/api/entries": (403, "application/json", "{}")},
        {"/api/ask": (500, "application/json", "{}")},
        {"/api/ask": (200, "application/json", json.dumps({"status": "bogus"}))},
        {"/api/ask": (503, "application/json", json.dumps({"error": "not_ready"}))},
    ],
)
def test_smoke_fails_on_each_bad_response(override):
    fails, _ = d.smoke(fetcher(**override), False)
    assert fails


def test_busy_is_a_warning_not_a_failure():
    busy = (503, "application/json", json.dumps({"error": "busy"}))
    fails, warns = d.smoke(fetcher(**{"/api/ask": busy}), False)
    assert fails == [] and len(warns) == 1


def test_first_deploy_503_exception_only_when_flagged():
    over = {
        "/health": (503, "application/json", "{}"),
        "/api/ask": (503, "application/json", json.dumps({"error": "not_ready"})),
    }
    fails, warns = d.smoke(fetcher(**over), True)
    assert fails == [] and len(warns) == 2
    assert d.smoke(fetcher(**over), False)[0]


def test_smoke_cli_needs_token_and_https(monkeypatch):
    monkeypatch.delenv("SMOKE_TOKEN", raising=False)
    assert d.main(["smoke", "https://x.run.app"]) == 2
    monkeypatch.setenv("SMOKE_TOKEN", "t")
    assert d.main(["smoke", "http://x.run.app"]) == 2


# Workflow structure (AC-4): federation, pins, no expression injection.


def load():
    return yaml.safe_load(WORKFLOW.read_text())


def test_workflow_triggers_and_least_privilege():
    wf = load()
    on = wf.get("on") or wf[True]
    assert on["push"]["branches"] == ["development"] and "workflow_dispatch" in on
    assert wf["permissions"] == {"contents": "read"}
    assert list(wf["jobs"]) == ["deploy", "worker"]  # worker: issue #101 rollout
    assert wf["jobs"]["deploy"]["permissions"] == {
        "contents": "read",
        "id-token": "write",
    }
    assert wf["concurrency"]["cancel-in-progress"] is False


def test_workflow_actions_pinned_and_no_inline_expressions_in_run():
    steps = load()["jobs"]["deploy"]["steps"]
    for s in steps:
        if "uses" in s:
            assert len(s["uses"].split("@")[1]) == 40, s["uses"]
        if "run" in s:
            assert "${{" not in s["run"], s.get("name")


def test_image_build_passes_commit_as_build_sha():
    (build,) = [s for s in load()["jobs"]["deploy"]["steps"] if s.get("id") == "digest"]
    assert '--build-arg "BUILD_SHA=${GITHUB_SHA}"' in build["run"]


def test_unauthenticated_request_must_be_sent_to_google_sign_in():
    def f(unauth):
        return lambda m, p, b, auth=True: fetcher()(m, p, b, auth) if auth else unauth

    fails, warns = d.smoke(f((200, "text/html", '<div id="root">')), False)
    assert any("not behind IAP" in x for x in fails)
    fails, warns = d.smoke(f((403, "", "")), False)
    assert fails == [] and len(warns) == 1


def test_redirect_with_token_fails_with_iap_message():
    def fetch(m, p, b, auth=True):
        return (302, "", d.GOOGLE_SIGNIN_HOST)

    fails, _ = d.smoke(fetch, False)
    assert len(fails) == 1 and "IAP rejected" in fails[0]


def test_http_fetch_never_sends_token_to_redirect_target():
    import threading
    from http.server import BaseHTTPRequestHandler, HTTPServer

    seen = []

    class Target(BaseHTTPRequestHandler):
        def do_GET(self):
            seen.append(self.headers.get("Authorization"))
            self.send_response(200)
            self.end_headers()

        log_message = lambda *a: None  # noqa: E731

    target = HTTPServer(("127.0.0.1", 0), Target)

    class Origin(BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(302)
            loc = f"http://127.0.0.1:{target.server_port}/x?secret=1"
            self.send_header("Location", loc)
            self.end_headers()

        log_message = lambda *a: None  # noqa: E731

    origin = HTTPServer(("127.0.0.1", 0), Origin)
    for srv in (target, origin):
        threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        fetch = d.http_fetch(f"http://127.0.0.1:{origin.server_port}", "TOKEN")
        status, _, text = fetch("GET", "/", None, True)
    finally:
        origin.shutdown()
        target.shutdown()
    assert status == 302 and text == "127.0.0.1"  # host only, no query
    assert seen == []


def test_smoke_cli_reports_connection_errors(monkeypatch, capsys):
    monkeypatch.setenv("SMOKE_TOKEN", "t")
    assert d.main(["smoke", "https://127.0.0.1:1"]) == 1
    assert "::error::smoke request failed" in capsys.readouterr().err


# ---- service env rolled by the deploy (ADR-009, issue 58) ----

PRINCIPALS = "owner@example.com,deployer@dev-archivist.iam.gserviceaccount.com"


def runtime(secrets=None):
    return {
        "env": {"ASK_TOP_K": "8", "ALLOWED_PRINCIPALS": PRINCIPALS, "Q": 'a "b"'},
        "secrets": secrets or {},
    }


def rev_env(rt, secrets=None):
    env = [{"name": k, "value": v} for k, v in rt["env"].items()]
    for k, v in (secrets or {}).items():
        ref = {"name": v, "key": "latest"}
        env.append({"name": k, "valueFrom": {"secretKeyRef": ref}})
    return {"spec": {"containers": [{"env": env}]}}


def test_env_file_keeps_commas_and_quotes():
    assert json.loads(d.env_file(runtime())) == runtime()["env"]
    assert PRINCIPALS in d.env_file(runtime())


def test_secrets_flag_on_and_off():
    assert d.secrets_flag(runtime()) == ""
    assert (
        d.secrets_flag(runtime({"OPENROUTER_API_KEY": "openrouter-api-key"}))
        == "OPENROUTER_API_KEY=openrouter-api-key:latest"
    )


def test_env_matches_equal_with_and_without_secrets():
    assert d.env_mismatches(runtime(), rev_env(runtime())) == []
    sec = {"OPENROUTER_API_KEY": "openrouter-api-key"}
    assert d.env_mismatches(runtime(sec), rev_env(runtime(sec), sec)) == []


def test_env_matches_reports_missing_extra_and_different():
    rt = runtime()
    rev = rev_env(rt)
    env = rev["spec"]["containers"][0]["env"]
    env[:] = [e for e in env if e["name"] != "ASK_TOP_K"]  # missing
    env.append({"name": "STALE", "value": "1"})  # extra
    env[0]["value"] = "other"  # different (ALLOWED_PRINCIPALS)
    out = d.env_mismatches(rt, rev)
    assert "env ASK_TOP_K missing on the candidate" in out
    assert "env STALE unexpected on the candidate" in out
    assert "env ALLOWED_PRINCIPALS differs" in out


def test_env_matches_plain_mismatch_prints_no_values():
    want = {"env": {"ASK_TOP_K": "WANT-SENTINEL"}, "secrets": {}}
    got = {
        "spec": {
            "containers": [{"env": [{"name": "ASK_TOP_K", "value": "GOT-SENTINEL"}]}]
        }
    }
    assert d.env_mismatches(want, got) == ["env ASK_TOP_K differs"]


def test_env_matches_secret_reference_checks():
    sec = {"OPENROUTER_API_KEY": "openrouter-api-key"}
    rt = runtime(sec)
    assert d.env_mismatches(rt, rev_env(runtime())) == [
        "secret OPENROUTER_API_KEY missing on the candidate"
    ]
    assert d.env_mismatches(runtime(), rev_env(runtime(), sec)) == [
        "secret OPENROUTER_API_KEY unexpected on the candidate"
    ]
    other = {"OPENROUTER_API_KEY": "gemini-api-key"}
    assert d.env_mismatches(rt, rev_env(runtime(), other)) == [
        "secret OPENROUTER_API_KEY differs: want secret id "
        "'openrouter-api-key:latest', got 'gemini-api-key:latest'"
    ]


def test_cli_render_env_and_env_matches(tmp_path, monkeypatch, capsys):
    monkeypatch.delenv("GITHUB_OUTPUT", raising=False)
    rt = runtime({"GEMINI_API_KEY": "gemini-api-key"})
    rtf, out, rev = tmp_path / "rt.json", tmp_path / "env.yaml", tmp_path / "rev.json"
    rtf.write_text(json.dumps(rt))
    assert d.main(["render-env", str(rtf), str(out)]) == 0
    assert "secrets=GEMINI_API_KEY=gemini-api-key:latest" in capsys.readouterr().out
    assert json.loads(out.read_text()) == rt["env"]
    rev.write_text(json.dumps(rev_env(rt, rt["secrets"])))
    assert d.main(["env-matches", str(rtf), str(rev)]) == 0
    rev.write_text(json.dumps(rev_env(runtime())))
    assert d.main(["env-matches", str(rtf), str(rev)]) == 1


@pytest.mark.parametrize("path", [WORKFLOW, Path(".github/workflows/deploy-prod.yml")])
def test_workflows_roll_env_and_gate_before_smoke(path):
    steps = yaml.safe_load(path.read_text())["jobs"]["deploy"]["steps"]
    names = [s.get("name", "") for s in steps]
    runs = {s.get("name", ""): s.get("run", "") for s in steps}
    apply_ = names.index("Terraform apply (the saved plan)")
    read = names.index("Read the service runtime (Terraform output)")
    cand = names.index("Deploy candidate revision (no traffic)")
    gate = names.index("Candidate environment matches Terraform")
    smoke = names.index("Smoke candidate through IAP")
    shift = names.index("Shift traffic to the candidate")
    assert apply_ < read < cand < gate < smoke < shift
    deploy = runs["Deploy candidate revision (no traffic)"]
    assert '--env-vars-file "$RUNNER_TEMP/env.yaml"' in deploy
    assert "--set-secrets" in deploy and "--clear-secrets" in deploy
    assert "service_runtime" in runs["Read the service runtime (Terraform output)"]
    assert "env-matches" in runs["Candidate environment matches Terraform"]


def _tf_block(tf, header):
    """Body of the top-level HCL block from `header` (to a column-0 brace)."""
    start = tf.index(header)
    return tf[start : tf.index("\n}\n", start)]


def _ignored(block):
    """Entries of the first `ignore_changes = [ ... ]` list, comments stripped."""
    body = re.search(r"ignore_changes\s*=\s*\[\n(.*?)\n\s*\]", block, re.S).group(1)
    lines = (ln.split("#")[0].strip().rstrip(",") for ln in body.splitlines())
    return [ln for ln in lines if ln]


def test_service_ignores_env_and_exposes_service_runtime():
    tf = Path("infra/app/main.tf").read_text()
    service = _tf_block(tf, 'resource "google_cloud_run_v2_service" "web"')
    assert "template[0].containers[0].env" in _ignored(service)
    output = _tf_block(tf, 'output "service_runtime"')
    value = re.search(r"value\s*=\s*\{(.*)\}", output, re.S).group(1)
    assert dict(re.findall(r"(\w+)\s*=\s*(local\.\w+)", value)) == {
        "env": "local.service_env",
        "secrets": "local.service_secrets",
    }
