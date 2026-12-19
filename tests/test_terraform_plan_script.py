"""Offline test of the live path of terraform-plan.sh (fake terraform binary)."""

import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

SCRIPT = (
    Path(__file__).resolve().parents[1] / ".github" / "scripts" / "terraform-plan.sh"
)

FAKE_TERRAFORM = """#!/usr/bin/env bash
echo "$@" >> "$FAKE_LOG"
case "$1" in
  init) exit 0 ;;
  plan) cat "$FAKE_PLAN_OUT"; exit "${FAKE_RC:-0}" ;;
  show) if [ "$2" = "-json" ]; then cat "$FAKE_JSON"; else cat "$FAKE_TEXT"; fi ;;
esac
"""

PLAN_JSON = {
    "resource_changes": [
        {"address": "google_a.create", "change": {"actions": ["create"]}},
        {"address": "google_a.update", "change": {"actions": ["update"]}},
        {"address": "google_firestore_database.db", "change": {"actions": ["delete"]}},
        {"address": "google_x.y", "change": {"actions": ["delete", "create"]}},
        {"address": "google_iap_settings.app[0]", "change": {"actions": ["delete"]}},
        {"address": "google_n.o", "change": {"actions": ["no-op"]}},
    ]
}
PLAN_TEXT = (
    "# google_a.update will be updated\n"
    '  client_secret = "GOCSPX-abc123"\n'
    "  member = serviceAccount:owner@example.com @everyone\n"
    "```\nbreakout\n"
)


@pytest.fixture
def env(tmp_path):
    work = tmp_path / "work"
    (work / "infra" / "app").mkdir(parents=True)
    runner = tmp_path / "runner"
    runner.mkdir()
    binary = tmp_path / "terraform"
    binary.write_text(FAKE_TERRAFORM)
    binary.chmod(0o755)
    (tmp_path / "plan.json").write_text(json.dumps(PLAN_JSON))
    (tmp_path / "plan.txt").write_text(PLAN_TEXT)
    (tmp_path / "plan.out").write_text("Plan: 1 to add\n")
    return {
        **os.environ,
        "TF_ENV": "dev",
        "PROJECT_ID": "dev-archivist",
        "OWNER_EMAIL": "owner@example.com",
        "EXTRA_VARS": '{"ask_daily_limit": 5, "secrets_ready": true}',
        "RUNNER_TEMP": str(runner),
        # Outside the workspace, as in the workflow: checkout empties the workspace.
        "OUT_DIR": str(runner / "out"),
        "GITHUB_STEP_SUMMARY": str(tmp_path / "summary.md"),
        "TERRAFORM": str(binary),
        "APP_DIR": str(work / "infra" / "app"),
        "FAKE_LOG": str(tmp_path / "log"),
        "FAKE_JSON": str(tmp_path / "plan.json"),
        "FAKE_TEXT": str(tmp_path / "plan.txt"),
        "FAKE_PLAN_OUT": str(tmp_path / "plan.out"),
    }


def run(env, mode="run"):
    bash = shutil.which("bash") or "bash"
    return subprocess.run(  # noqa: S603
        [bash, str(SCRIPT), mode],
        env=env,
        capture_output=True,
        text=True,
        cwd=env["APP_DIR"],
    )


def test_success_writes_summary_redacted_and_forces_secrets_off(env):
    result = run(env)
    assert result.returncode == 0, result.stderr
    md = (Path(env["OUT_DIR"]) / "plan-dev.md").read_text()
    assert "1 to add, 1 to change, 1 to destroy, 1 to replace" in md
    assert "`google_firestore_database.db` (destroy)" in md
    assert "`google_x.y` (replace)" in md
    assert "Not a real destroy" in md and "google_iap_settings.app[0]" in md
    assert "GOCSPX" not in md and "owner@example.com" not in md and "@" not in md
    assert "```\nbreakout" not in md
    log = Path(env["FAKE_LOG"]).read_text()
    assert "plan -lock=false -input=false" in log
    tfvars = json.loads((Path(env["RUNNER_TEMP"]) / "plan.tfvars.json").read_text())
    assert tfvars["secrets_ready"] is False and tfvars["iap_oauth_client_id"] == ""
    assert tfvars["ask_daily_limit"] == 5


def test_plan_failure_returns_rc_and_writes_failed_markdown(env):
    env["FAKE_RC"] = "1"
    Path(env["FAKE_PLAN_OUT"]).write_text("Error: denied for owner@example.com\n")
    result = run(env)
    assert result.returncode == 1
    md = (Path(env["OUT_DIR"]) / "plan-dev.md").read_text()
    assert "FAILED" in md and "owner@example.com" not in md


def test_notice_written_only_when_no_plan_markdown(env):
    env["STEP_OUTCOMES"] = (
        "checkout=success auth=failure setup-terraform=skipped plan=skipped"
    )
    assert run(env, "notice").returncode == 0
    md = (Path(env["OUT_DIR"]) / "plan-dev.md").read_text()
    assert "FAILED before a plan was produced" in md and "auth" in md
    (Path(env["OUT_DIR"]) / "plan-dev.md").write_text("existing")
    run(env, "notice")
    assert (Path(env["OUT_DIR"]) / "plan-dev.md").read_text() == "existing"
