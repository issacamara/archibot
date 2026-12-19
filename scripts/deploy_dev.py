#!/usr/bin/env python3
"""Decision logic for .github/workflows/deploy-dev.yml (issue #21, ADR-005, ADR-006).

Kept out of the workflow YAML so it is unit-tested (tests/test_deploy_dev.py). Standard library only.
Every command reads files or environment variables, never prints a token, and exits non-zero on failure.
"""

import argparse
import json
import os
import re
import sys
import urllib.error
import urllib.parse
import urllib.request

# SAD "Review and apply": never destroy (or replace) these through CI.
PROTECTED_TYPES = ("google_firestore_database", "google_storage_bucket")
DIGEST_RE = re.compile(r"^sha256:[0-9a-f]{64}\Z")
SHA_RE = re.compile(r"^[0-9a-f]{40}\Z")  # \Z: no trailing newline
PLACEHOLDER_IMAGE = "us-docker.pkg.dev/cloudrun/container/hello"
REQUIRED_VARS = ("GCP_WIF_PROVIDER", "GCP_DEPLOYER_SA", "GCP_PROJECT_ID", "OWNER_EMAIL")
# One fixed, generic, in-scope-agnostic question: any valid AskResult status (or busy) passes.
ASK_BODY = {
    "mode": "study",
    "form": "explanation",
    "question": "What is data governance?",
}
ASK_STATUSES = {
    "answered_full",
    "answered_partial",
    "out_of_scope",
    "no_passage",
    "clarify",
}


def protected_destroys(plan: dict) -> list[str]:
    """Addresses of protected resources the plan deletes or replaces (delete in actions)."""
    return [
        rc["address"]
        for rc in plan.get("resource_changes") or []
        if rc.get("type") in PROTECTED_TYPES and "delete" in rc["change"]["actions"]
    ]


def parse_digest(metadata: dict) -> str:
    """containerimage.digest from `docker buildx build --metadata-file`."""
    digest = metadata.get("containerimage.digest", "")
    if not DIGEST_RE.match(digest):
        raise ValueError(f"no valid image digest in build metadata: {digest!r}")
    return digest


def config_missing(env: dict) -> list[str]:
    return [n for n in REQUIRED_VARS if not env.get(n)]


def serving_revision(service: dict) -> str:
    """Revision holding the most traffic in `gcloud run services describe --format=json`."""
    traffic = [
        t for t in service.get("status", {}).get("traffic", []) if t.get("revisionName")
    ]
    if not traffic:
        raise ValueError("service has no serving revision")
    return max(traffic, key=lambda t: t.get("percent", 0))["revisionName"]


def revision_image(revision: dict) -> str:
    """Image of `gcloud run revisions describe --format=json` (v1 Revision)."""
    return revision["spec"]["containers"][0]["image"]


def is_first_deploy(serving_image: str, repo: str) -> bool:
    """True only while the SERVING revision runs an image outside our repository.

    The service template image is not used: `gcloud run deploy --no-traffic` replaces it with the
    candidate, so after a failed first attempt it would wrongly look like a later deploy.
    """
    return not serving_image.startswith((repo + "@", repo + ":"))


def candidate_url(service: dict, tag: str) -> str:
    for t in service.get("status", {}).get("traffic", []):
        if t.get("tag") == tag and t.get("url", "").startswith("https://"):
            return t["url"]
    raise ValueError(f"no URL for tag {tag}")


def model_ids(service: dict) -> dict:
    env = service["spec"]["template"]["spec"]["containers"][0].get("env", [])
    wanted = ("PRIMARY_MODEL_ID", "FALLBACK_MODEL_ID", "EMBEDDING_MODEL_ID")
    return {e["name"]: e.get("value", "") for e in env if e["name"] in wanted}


# ---- service environment (ADR-009): Terraform output service_runtime -> gcloud flags -> gate ----


def env_file(runtime: dict) -> str:
    """Body for `gcloud run deploy --env-vars-file`. JSON is valid YAML and keeps commas and quotes
    in values (ALLOWED_PRINCIPALS) intact, which --set-env-vars cannot."""
    return json.dumps({k: str(v) for k, v in runtime["env"].items()}, indent=2)


def secrets_flag(runtime: dict) -> str:
    """Value for --set-secrets ("NAME=secret:latest,..."); empty means use --clear-secrets."""
    return ",".join(f"{k}={v}:latest" for k, v in sorted(runtime["secrets"].items()))


def env_mismatches(runtime: dict, revision: dict) -> list[str]:
    """Differences between service_runtime and `gcloud run revisions describe --format=json` (v1)."""
    plain, secrets = {}, {}
    for e in revision["spec"]["containers"][0].get("env", []):
        ref = e.get("valueFrom", {}).get("secretKeyRef")
        if ref:
            secrets[e["name"]] = f"{ref['name']}:{ref['key']}"
        else:
            plain[e["name"]] = e.get("value", "")
    want_secrets = {k: f"{v}:latest" for k, v in runtime["secrets"].items()}
    out = []
    for kind, want, got in (
        ("env", {k: str(v) for k, v in runtime["env"].items()}, plain),
        ("secret", want_secrets, secrets),
    ):
        for k in sorted(want.keys() | got.keys()):
            if k not in got:
                out.append(f"{kind} {k} missing on the candidate")
            elif k not in want:
                out.append(f"{kind} {k} unexpected on the candidate")
            elif want[k] != got[k]:
                # names and secret ids only: a plain value may hold a secret by mistake
                if kind == "secret":
                    out.append(
                        f"{kind} {k} differs: want secret id {want[k]!r}, got {got[k]!r}"
                    )
                else:
                    out.append(f"{kind} {k} differs")
    return out


# ---- smoke assertions: pure, return (failures, warnings) ----


def check_shell(status: int, ctype: str, body: str) -> list[str]:
    if status != 200 or "text/html" not in ctype or 'id="root"' not in body:
        return [
            f"/ expected the React shell (200 html with root div), got {status} {ctype}"
        ]
    return []


def check_healthz(
    status: int, body: dict | None, first_deploy: bool
) -> tuple[list[str], list[str]]:
    if (
        status == 200
        and body
        and body.get("status") == "ok"
        and body.get("index_version")
    ):
        return [], []
    if status == 503 and first_deploy:
        return [], [
            "/health 503 accepted: first deploy, no index yet (documented SAD exception)"
        ]
    return [f"/health expected 200 with index_version, got {status}"], []


def check_entries(status: int, body) -> list[str]:
    if status != 200 or not isinstance(body, list):
        return [f"GET /api/entries expected 200 list, got {status}"]
    return []


def check_ask(
    status: int, body: dict | None, first_deploy: bool
) -> tuple[list[str], list[str]]:
    err = (body or {}).get("error")
    if status == 200 and (body or {}).get("status") in ASK_STATUSES:
        return [], []
    if status == 503 and err == "busy":
        return [], [
            "/api/ask busy: free model quota outside the release (warning only)"
        ]
    if status == 503 and err == "not_ready" and first_deploy:
        return [], ["/api/ask not_ready accepted: first deploy, no index yet"]
    return [
        f"POST /api/ask expected a valid status, got {status} {err or ''}".strip()
    ], []


GOOGLE_SIGNIN_HOST = "accounts.google.com"


def smoke(fetch, first_deploy: bool) -> tuple[list[str], list[str]]:
    """fetch(method, path, json_body, auth=True) -> (status, content_type, text).

    A 3xx answer carries the Location host (nothing else) as text; it is never followed.
    Returns (failures, warnings).
    """

    def js(text):
        try:
            return json.loads(text)
        except ValueError:
            return None

    def redirected(path, status, host):
        why = (
            "IAP rejected the deployer ID token (sign-in redirect)"
            if host == GOOGLE_SIGNIN_HOST
            else "unexpected redirect"
        )
        return [f"{path} answered {status} redirect to host {host or '(relative)'}: {why}"]

    fails: list[str] = []
    warns: list[str] = []
    # T1 evidence: without a token the candidate must send the caller to Google sign-in.
    s, _, t = fetch("GET", "/", None, False)
    if s // 100 == 3 and t == GOOGLE_SIGNIN_HOST:
        pass
    elif s // 100 == 2:
        fails.append(f"T1: unauthenticated GET / answered {s}: candidate is not behind IAP")
    else:
        warns.append(f"T1: unauthenticated GET / answered {s} {t}, expected sign-in redirect")

    for method, path, body in (
        ("GET", "/", None),
        ("GET", "/health", None),
        ("GET", "/api/entries", None),
        ("POST", "/api/ask", ASK_BODY),
    ):
        s, c, t = fetch(method, path, body, True)
        if s // 100 == 3:
            return fails + redirected(path, s, t), warns
        if path == "/":
            fails += check_shell(s, c, t)
        elif path == "/health":
            f, w = check_healthz(s, js(t), first_deploy)
            fails, warns = fails + f, warns + w
        elif path == "/api/entries":
            fails += check_entries(s, js(t))
        else:
            f, w = check_ask(s, js(t), first_deploy)
            fails, warns = fails + f, warns + w
    return fails, warns


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """urllib would re-send Authorization to the redirect target; never follow."""

    def redirect_request(self, *args, **kwargs):
        return None


def http_fetch(base: str, token: str):
    opener = urllib.request.build_opener(_NoRedirect)

    def fetch(method, path, body, auth=True):
        data = json.dumps(body).encode() if body is not None else None
        headers = {"Authorization": f"Bearer {token}"} if auth else {}
        if data:
            headers["Content-Type"] = "application/json"
        req = urllib.request.Request(
            base.rstrip("/") + path, data=data, headers=headers, method=method
        )
        try:
            with opener.open(req, timeout=120) as r:
                return (
                    r.status,
                    r.headers.get("content-type", ""),
                    r.read().decode(errors="replace"),
                )
        except urllib.error.HTTPError as e:
            if e.code // 100 == 3:  # host only: the query may carry sign-in state
                return e.code, "", urllib.parse.urlsplit(e.headers.get("Location", "")).hostname or ""
            return e.code, e.headers.get("content-type", ""), e.read().decode(errors="replace")

    return fetch


# ---- CLI ----


def _load(path):
    with open(path) as fh:
        return json.load(fh)


def _out(name, value):
    line = f"{name}={value}"
    path = os.environ.get("GITHUB_OUTPUT")
    if path:
        with open(path, "a") as fh:
            fh.write(line + "\n")
    print(line)


def main(argv=None) -> int:
    p = argparse.ArgumentParser()
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("check-config")
    sub.add_parser("guard-plan").add_argument("plan_json")
    sub.add_parser("parse-digest").add_argument("metadata_json")
    for name in ("serving-revision", "model-ids"):
        sub.add_parser(name).add_argument("service_json")
    c = sub.add_parser("first-deploy")
    c.add_argument("revision_json")
    c.add_argument("repo")
    c = sub.add_parser("render-env")
    c.add_argument("runtime_json")
    c.add_argument("env_file_out")
    c = sub.add_parser("env-matches")
    c.add_argument("runtime_json")
    c.add_argument("revision_json")
    c = sub.add_parser("candidate-url")
    c.add_argument("service_json")
    c.add_argument("tag")
    c = sub.add_parser("smoke")
    c.add_argument("base_url")
    c.add_argument("--first-deploy", action="store_true")
    a = p.parse_args(argv)

    if a.cmd == "check-config":
        missing = config_missing(os.environ)
        _out("configured", "false" if missing else "true")
        if missing:
            print(
                "missing repository variables (DEV_ prefix): " + ", ".join(missing),
                file=sys.stderr,
            )
        deploy = os.environ.get("SECRETS_READY") == "true" and bool(
            os.environ.get("IAP_OAUTH_CLIENT_ID")
        )
        _out("deploy", "true" if deploy and not missing else "false")
    elif a.cmd == "guard-plan":
        bad = protected_destroys(_load(a.plan_json))
        if bad:
            print(
                "DESTROY GUARD: plan deletes protected resources: " + ", ".join(bad),
                file=sys.stderr,
            )
            return 1
        print("destroy guard passed")
    elif a.cmd == "parse-digest":
        _out("digest", parse_digest(_load(a.metadata_json)))
    elif a.cmd == "serving-revision":
        _out("revision", serving_revision(_load(a.service_json)))
    elif a.cmd == "first-deploy":
        _out(
            "first_deploy",
            str(is_first_deploy(revision_image(_load(a.revision_json)), a.repo)).lower(),
        )
    elif a.cmd == "render-env":
        runtime = _load(a.runtime_json)
        with open(a.env_file_out, "w") as fh:
            fh.write(env_file(runtime))
        _out("secrets", secrets_flag(runtime))
    elif a.cmd == "env-matches":
        bad = env_mismatches(_load(a.runtime_json), _load(a.revision_json))
        for b in bad:
            print(f"::error::candidate environment: {b}")
        print("env-matches " + ("FAILED" if bad else "passed"))
        return 1 if bad else 0
    elif a.cmd == "candidate-url":
        _out("url", candidate_url(_load(a.service_json), a.tag))
    elif a.cmd == "model-ids":
        print(json.dumps(model_ids(_load(a.service_json))))
    elif a.cmd == "smoke":
        token = os.environ.get("SMOKE_TOKEN", "")
        if not token or not a.base_url.startswith("https://"):
            print("smoke needs SMOKE_TOKEN and an https base URL", file=sys.stderr)
            return 2
        try:
            fails, warns = smoke(http_fetch(a.base_url, token), a.first_deploy)
        except (urllib.error.URLError, OSError) as e:  # timeouts are OSError
            print(f"::error::smoke request failed: {type(e).__name__}", file=sys.stderr)
            return 1
        for w in warns:
            print(f"::warning::{w}")
        for f in fails:
            print(f"::error::{f}")
        print("smoke " + ("FAILED" if fails else "passed"))
        return 1 if fails else 0
    return 0


if __name__ == "__main__":
    sys.exit(main())
