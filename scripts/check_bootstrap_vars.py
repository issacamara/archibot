"""Check the bootstrap workflow vars file and that no other vars file is tracked."""

import json
import re
import subprocess
import sys
from pathlib import PurePosixPath

VARS_FILE = "infra/bootstrap/workflow/dev.vars.json"
BOOTSTRAP_DIR = "infra/bootstrap"
SCHEMA = {
    "project_id": str,
    "environment": str,
    "region": str,
    "budget_amount": (int, float),
    "budget_currency": str,
}
SECRET_KEY = re.compile(r"key|secret|token|password|credential|billing", re.IGNORECASE)
VARS_LIKE = re.compile(r"\.vars\.json$|tfvars", re.IGNORECASE)


def check_values(data):
    """Return violations for the parsed JSON content."""
    if not isinstance(data, dict):
        return [f"{VARS_FILE} must hold a JSON object"]
    problems = []
    for key in sorted(data):
        if key not in SCHEMA:
            kind = "secret-looking " if SECRET_KEY.search(key) else ""
            problems.append(f"{kind}key not allowed: {key}")
    for key, expected in SCHEMA.items():
        if key not in data:
            problems.append(f"missing key: {key}")
            continue
        value = data[key]
        if isinstance(value, bool) or not isinstance(value, expected):
            problems.append(f"wrong type for {key}: {type(value).__name__}")
    return problems


def check_tracked(tracked):
    """Return violations for tracked files under infra/bootstrap."""
    problems = []
    for path in tracked:
        if not path.startswith(BOOTSTRAP_DIR + "/") or path == VARS_FILE:
            continue
        name = PurePosixPath(path).name
        if not VARS_LIKE.search(name):
            continue
        parent = PurePosixPath(path).parent.as_posix()
        in_env = parent == f"{BOOTSTRAP_DIR}/env"
        if in_env and re.fullmatch(r"[^/]+\.tfvars\.example", name):
            continue
        problems.append(f"additional vars file tracked: {path}")
    return problems


def check(read_text, tracked):
    """Run all checks; read_text(path) returns the file text."""
    if VARS_FILE not in tracked:
        return [f"{VARS_FILE} is not tracked"] + check_tracked(tracked)
    try:
        data = json.loads(read_text(VARS_FILE))
    except ValueError as exc:
        return [f"{VARS_FILE} is not valid JSON: {exc}"] + check_tracked(tracked)
    return check_values(data) + check_tracked(tracked)


def main():
    tracked = subprocess.run(  # noqa: S603
        ["git", "ls-files", BOOTSTRAP_DIR],  # noqa: S607
        check=True,
        capture_output=True,
        text=True,
    ).stdout.splitlines()

    def read_text(path):
        with open(path, encoding="utf-8") as handle:
            return handle.read()

    problems = check(read_text, tracked)
    for problem in problems:
        print(problem, file=sys.stderr)
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
