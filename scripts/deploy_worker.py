#!/usr/bin/env python3
"""Checks for the private evaluation worker rollout (issue #101, evaluation ADR docs/architecture/evaluation/ADR-012-evaluation-runs.md).

Used by the `worker` job of .github/workflows/deploy-dev.yml and deploy-prod.yml and unit-tested in
tests/test_deploy_worker.py. Standard library only; reads `gcloud ... --format=json` files or environment variables,
never prints a token and exits non-zero on failure.

Checks: private ingress and scale to zero, OIDC-only invoker (the queue's service account), the start command of the
worker contract, a request timeout within the engine lease, and denied calls from outside (no token, deployer token).
"""

import argparse
import json
import os
import sys
import urllib.error
import urllib.request

# archivist.engine.LEASE_TTL_S; tests/test_deploy_worker.py fails when the two differ.
LEASE_TTL_S = 600
STAGE_PATH = "/internal/evaluation-stage"
RECONCILE_PATH = "/internal/evaluation-reconcile"
COMMAND = ["uvicorn"]
ARGS_HEAD = ["--factory", "archivist.worker_app:create_app"]
INVOKER = "roles/run.invoker"
PUBLIC_MEMBERS = ("allUsers", "allAuthenticatedUsers")
DENIED = (
    401,
    403,
    404,
)  # 404: internal-only ingress hides the service from outside callers


def private_problems(service: dict) -> list[str]:
    """`gcloud run services describe archivist-worker --format=json` (Knative v1 shape)."""
    meta = service.get("metadata", {}).get("annotations", {})
    tmpl = service.get("spec", {}).get("template", {})
    tmeta = tmpl.get("metadata", {}).get("annotations", {})
    out = []
    ingress = meta.get("run.googleapis.com/ingress")
    if ingress != "internal":
        out.append(f"ingress is {ingress!r}, expected 'internal'")
    if meta.get("run.googleapis.com/iap-enabled") == "true":
        out.append("IAP must be off on the worker (OIDC invoker only)")
    if tmeta.get("autoscaling.knative.dev/minScale", "0") != "0":
        out.append("minScale must be 0 (scale to zero)")
    if tmeta.get("autoscaling.knative.dev/maxScale") != "1":
        out.append("maxScale must be 1")
    timeout = tmpl.get("spec", {}).get("timeoutSeconds")
    if not isinstance(timeout, int) or not 0 < timeout < LEASE_TTL_S:
        out.append(
            f"request timeout {timeout!r} must be below the {LEASE_TTL_S} s lease"
        )
    return out


def invoker_problems(policy: dict, tasks_sa: str) -> list[str]:
    """`gcloud run services get-iam-policy archivist-worker --format=json`."""
    want = f"serviceAccount:{tasks_sa}"
    out = []
    invokers = []
    for b in policy.get("bindings") or []:
        members = b.get("members") or []
        out += [f"{m} holds {b.get('role')}" for m in members if m in PUBLIC_MEMBERS]
        if b.get("role") == INVOKER:
            invokers += members
    if want not in invokers:
        out.append(f"{want} is not an invoker")
    out += [
        f"unexpected invoker {m}"
        for m in invokers
        if m != want and m not in PUBLIC_MEMBERS
    ]
    return out


def command_problems(revision: dict) -> list[str]:
    """`gcloud run revisions describe <worker revision> --format=json`."""
    c = (revision.get("spec", {}).get("containers") or [{}])[0]
    out = []
    if c.get("command") != COMMAND:
        out.append(f"command is {c.get('command')!r}, expected {COMMAND!r}")
    args = c.get("args") or []
    if args[: len(ARGS_HEAD)] != ARGS_HEAD:
        out.append(f"args start with {args[:2]!r}, expected {ARGS_HEAD!r}")
    return out


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a, **k):
        return None


def denied_problems(base: str, token: str | None = None) -> list[str]:
    """Calls to the worker from outside must be denied. With `token` (the deployer's ID token for the worker audience)
    the call is still denied: only the queue's account is an invoker."""
    opener = urllib.request.build_opener(_NoRedirect)
    out = []
    for method, path in (
        ("GET", "/health"),
        ("POST", STAGE_PATH),
        ("POST", RECONCILE_PATH),
    ):
        req = urllib.request.Request(
            base.rstrip("/") + path,
            data=b"{}" if method == "POST" else None,
            method=method,
            headers={"Content-Type": "application/json"},
        )
        if token:
            req.add_header("Authorization", "Bearer " + token)
        try:
            status = opener.open(req, timeout=20).status
        except urllib.error.HTTPError as e:
            status = e.code
        label = "with deployer token" if token else "without token"
        if status not in DENIED:
            out.append(
                f"{method} {path} {label} answered {status}, expected one of {DENIED}"
            )
    return out


def _load(path):
    with open(path) as fh:
        return json.load(fh)


def _report(name: str, problems: list[str]) -> int:
    for p in problems:
        print(f"::error::{name}: {p}")
    print(f"{name} " + ("FAILED" if problems else "passed"))
    return 1 if problems else 0


def main(argv=None) -> int:
    p = argparse.ArgumentParser()
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("private").add_argument("service_json")
    c = sub.add_parser("invokers")
    c.add_argument("policy_json")
    c.add_argument("tasks_sa")
    sub.add_parser("command").add_argument("revision_json")
    c = sub.add_parser("denied")
    c.add_argument("base_url")
    a = p.parse_args(argv)
    if a.cmd == "private":
        return _report("worker-private", private_problems(_load(a.service_json)))
    if a.cmd == "invokers":
        return _report(
            "worker-invokers", invoker_problems(_load(a.policy_json), a.tasks_sa)
        )
    if a.cmd == "command":
        return _report("worker-command", command_problems(_load(a.revision_json)))
    if not a.base_url.startswith("https://"):
        print("denied needs an https base URL", file=sys.stderr)
        return 2
    try:
        probs = denied_problems(a.base_url)
        if os.environ.get("DENIED_TOKEN"):
            probs += denied_problems(a.base_url, os.environ["DENIED_TOKEN"])
    except (urllib.error.URLError, OSError) as e:
        print(
            f"::error::worker-denied request failed: {type(e).__name__}",
            file=sys.stderr,
        )
        return 1
    return _report("worker-denied", probs)


if __name__ == "__main__":
    sys.exit(main())
