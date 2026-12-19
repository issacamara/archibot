#!/usr/bin/env python3
"""Promotion logic for .github/workflows/deploy-prod.yml (issue #22, ADR-006).

Adds only what production needs beyond scripts/deploy_dev.py: the development commit of the promotion
merge, the dev image digest and the check that the copy in the prod registry is the same digest. The
destroy guard, revision, smoke and summary helpers are the dev ones (the workflow calls deploy_dev.py).
Standard library only; never prints a token; non-zero exit on failure.
"""

import argparse
import json
import os
import subprocess
import sys

try:  # imported as scripts.deploy_prod (tests) or run as a script (workflow)
    from scripts import deploy_dev as dev
except ImportError:
    import deploy_dev as dev

# Names the workflow maps the PROD_ repository variables (and DEV_GCP_PROJECT_ID, the copy source) to.
REQUIRED_VARS = (*dev.REQUIRED_VARS, "DEV_PROJECT_ID")
VAR_NAMES = {
    "GCP_WIF_PROVIDER": "PROD_GCP_WIF_PROVIDER",
    "GCP_DEPLOYER_SA": "PROD_GCP_DEPLOYER_SA",
    "GCP_PROJECT_ID": "PROD_GCP_PROJECT_ID",
    "OWNER_EMAIL": "PROD_OWNER_EMAIL",
    "DEV_PROJECT_ID": "DEV_GCP_PROJECT_ID",
}


def dev_commit(rev_parse) -> str:
    """HEAD^2 of the promotion merge. rev_parse(rev) -> sha or None (git rev-parse --verify)."""
    sha = rev_parse("HEAD^2")
    if not sha or not dev.SHA_RE.match(sha):
        raise ValueError(
            "HEAD is not a merge commit: the production promotion PR must use a merge commit "
            "(no squash or rebase) so HEAD^2 is the reviewed development commit (ADR-006)"
        )
    if rev_parse("HEAD^3"):
        raise ValueError(
            "HEAD has a third parent (octopus merge): the promotion PR must be a plain two-parent "
            "merge of development into main so HEAD^2 is the only promoted commit"
        )
    main_tree, dev_tree = rev_parse("HEAD^{tree}"), rev_parse("HEAD^2^{tree}")
    if not (
        main_tree
        and dev_tree
        and dev.SHA_RE.match(main_tree)
        and dev.SHA_RE.match(dev_tree)
        and main_tree == dev_tree
    ):
        raise ValueError(
            f"main tree {main_tree} differs from development tree {dev_tree} (HEAD^2): main holds "
            "changes development lacks (for example a hotfix not yet merged back into development), "
            "so Terraform would apply main's code while the image comes from development. Merge main "
            "into development, wait for its dev deploy, then promote again"
        )
    return sha


def hotfix_commit(value: str, is_ancestor) -> str:
    """Validate the workflow_dispatch input: a full lowercase SHA that is an ancestor of main's HEAD."""
    if not dev.SHA_RE.match(value):
        raise ValueError("hotfix_commit must be a full 40-character lowercase hex commit SHA")
    if not is_ancestor(value):
        raise ValueError(f"hotfix_commit {value} is not an ancestor of the HEAD of main")
    return value


def git_is_ancestor(sha: str) -> bool:
    return (
        subprocess.run(  # noqa: S603
            ["git", "merge-base", "--is-ancestor", sha, "HEAD"],  # noqa: S607
            capture_output=True,
        ).returncode
        == 0
    )


def git_rev_parse(rev: str) -> str | None:
    suffix = "" if rev.endswith("}") else "^{commit}"
    p = subprocess.run(  # noqa: S603
        ["git", "rev-parse", "--verify", "--quiet", rev + suffix],  # noqa: S607
        capture_output=True,
        text=True,
    )
    return p.stdout.strip() if p.returncode == 0 else None


def image_digest(described: dict) -> str:
    """image_summary.digest of `gcloud artifacts docker images describe --format=json`."""
    digest = described.get("image_summary", {}).get("digest", "")
    if not dev.DIGEST_RE.match(digest):
        raise ValueError(f"no valid image digest in registry answer: {digest!r}")
    return digest


def same_digest(source: str, copied: str) -> None:
    if source != copied:
        raise ValueError(
            f"prod digest {copied} differs from dev digest {source}: refusing to deploy"
        )


def _load(path):
    with open(path) as fh:
        return json.load(fh)


def _out(name, value):
    line = f"{name}={value}"
    if path := os.environ.get("GITHUB_OUTPUT"):
        with open(path, "a") as fh:
            fh.write(line + "\n")
    print(line)


def main(argv=None) -> int:
    p = argparse.ArgumentParser()
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("check-config")
    sub.add_parser("dev-commit")
    sub.add_parser("hotfix-commit")  # reads HOTFIX_COMMIT
    sub.add_parser("image-digest").add_argument("describe_json")
    c = sub.add_parser("same-digest")
    c.add_argument("source")
    c.add_argument("copied")
    a = p.parse_args(argv)
    try:
        if a.cmd == "check-config":
            missing = [n for n in REQUIRED_VARS if not os.environ.get(n)]
            _out("configured", "false" if missing else "true")
            if missing:
                print(
                    "missing repository variables: "
                    + ", ".join(VAR_NAMES[n] for n in missing),
                    file=sys.stderr,
                )
            ready = os.environ.get("SECRETS_READY") == "true" and bool(
                os.environ.get("IAP_OAUTH_CLIENT_ID")
            )
            _out("deploy", "true" if ready and not missing else "false")
        elif a.cmd == "dev-commit":
            _out("dev_commit", dev_commit(git_rev_parse))
        elif a.cmd == "hotfix-commit":
            _out(
                "hotfix_commit",
                hotfix_commit(os.environ.get("HOTFIX_COMMIT", ""), git_is_ancestor),
            )
        elif a.cmd == "image-digest":
            _out("digest", image_digest(_load(a.describe_json)))
        elif a.cmd == "same-digest":
            same_digest(a.source, a.copied)
    except ValueError as e:
        print(f"::error::{e}")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
