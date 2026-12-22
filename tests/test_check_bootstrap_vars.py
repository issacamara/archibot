import json
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import check_bootstrap_vars as cbv  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
GOOD = {
    "project_id": "dev-archibot",
    "environment": "dev",
    "region": "europe-west1",
    "budget_amount": 5,
    "budget_currency": "EUR",
}
BASE_TRACKED = [
    cbv.VARS_FILE,
    "infra/bootstrap/main.tf",
    "infra/bootstrap/env/dev.tfvars.example",
    "infra/bootstrap/env/prod.tfvars.example",
]


def run(data, tracked=BASE_TRACKED):
    return cbv.check(lambda _path: json.dumps(data), tracked)


def test_good_passes():
    assert run(GOOD) == []


def test_extra_key_fails():
    assert any("not allowed: extra" in p for p in run({**GOOD, "extra": "x"}))


def test_secret_looking_keys_fail():
    for key in ("billing_account_id", "api_key", "token"):
        problems = run({**GOOD, key: "x"})
        assert any("secret-looking" in p and key in p for p in problems)


def test_missing_key_fails():
    data = {k: v for k, v in GOOD.items() if k != "region"}
    assert "missing key: region" in run(data)


def test_wrong_types_fail():
    assert run({**GOOD, "budget_amount": "5"})
    assert run({**GOOD, "budget_amount": True})
    assert run({**GOOD, "project_id": 7})
    assert run({**GOOD, "budget_amount": 5.5}) == []


def test_non_object_and_invalid_json_fail():
    assert run([1])
    assert cbv.check(lambda _p: "{", BASE_TRACKED)


def test_untracked_vars_file_fails():
    assert cbv.check(lambda _p: json.dumps(GOOD), ["infra/bootstrap/main.tf"])


def test_additional_vars_files_fail():
    for extra in (
        "infra/bootstrap/workflow/prod.vars.json",
        "infra/bootstrap/env/dev.tfvars",
        "infra/bootstrap/terraform.tfvars",
        "infra/bootstrap/x.auto.tfvars.json",
        "infra/bootstrap/dev.tfvars.example",
        "infra/bootstrap/env/sub/dev.tfvars.example",
    ):
        assert any(extra in p for p in run(GOOD, BASE_TRACKED + [extra])), extra


def test_files_outside_bootstrap_ignored():
    assert run(GOOD, BASE_TRACKED + ["infra/app/x.tfvars"]) == []


def test_committed_file_passes():
    result = subprocess.run(
        [sys.executable, "scripts/check_bootstrap_vars.py"],
        cwd=ROOT,
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stderr
