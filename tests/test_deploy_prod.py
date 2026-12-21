"""deploy-prod.yml logic and structure (issue 22): HEAD^2, promotion, pins."""

import json
import re
import subprocess
from pathlib import Path

import pytest
import yaml

from scripts import deploy_prod as p

WORKFLOW = Path(".github/workflows/deploy-prod.yml")
DEV_WORKFLOW = Path(".github/workflows/deploy-dev.yml")
SHA = "a" * 40
DIGEST = "sha256:" + "a" * 64


def load(path=WORKFLOW):
    return yaml.safe_load(path.read_text())


TREE = "b" * 40


def revs(**kw):
    table = {"HEAD^2": SHA, "HEAD^3": None, "HEAD^{tree}": TREE, "HEAD^2^{tree}": TREE}
    table.update(kw)
    return table.get


def test_dev_commit_needs_a_merge_commit():
    assert p.dev_commit(revs()) == SHA
    for bad in (None, "", "HEAD^2", "abc123"):
        with pytest.raises(ValueError, match="merge commit"):
            p.dev_commit(revs(**{"HEAD^2": bad}))


def test_sha_and_digest_patterns_reject_a_trailing_newline():
    from scripts import deploy_dev as d

    assert d.SHA_RE.match(SHA) and not d.SHA_RE.match(SHA + "\n")
    assert d.DIGEST_RE.match(DIGEST) and not d.DIGEST_RE.match(DIGEST + "\n")


def test_dev_commit_rejects_a_third_parent():
    with pytest.raises(ValueError, match="third parent"):
        p.dev_commit(revs(**{"HEAD^3": "c" * 40}))


@pytest.mark.parametrize(
    "kw",
    [
        {"HEAD^{tree}": "d" * 40},
        {"HEAD^2^{tree}": "d" * 40},
        {"HEAD^{tree}": None, "HEAD^2^{tree}": None},  # fail closed on missing trees
        {"HEAD^{tree}": "x", "HEAD^2^{tree}": "x"},
    ],
)
def test_dev_commit_requires_equal_trees(kw):
    with pytest.raises(ValueError, match="differs from development tree"):
        p.dev_commit(revs(**kw))


def test_hotfix_commit_validation():
    assert p.hotfix_commit(SHA, lambda s: True) == SHA
    for bad in (
        "",
        "abc",
        SHA.upper(),
        SHA[:-1],
        SHA + "0",
        "HEAD",
        SHA + "\n::x",
        SHA + "\n",
    ):
        with pytest.raises(ValueError, match="40-character"):
            p.hotfix_commit(bad, lambda s: True)
    with pytest.raises(ValueError, match="ancestor"):
        p.hotfix_commit(SHA, lambda s: False)


def _git(cwd, *a):
    return subprocess.run(  # noqa: S603
        ["git", "-c", "user.name=t", "-c", "user.email=t@e.com", *a],  # noqa: S607
        cwd=cwd,
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()


def test_dev_commit_trees_and_parents_on_real_repos(tmp_path, monkeypatch):
    _git(tmp_path, "init", "-q", "-b", "main")
    _git(tmp_path, "commit", "-q", "--allow-empty", "-m", "base")
    for b in ("d", "e"):
        _git(tmp_path, "checkout", "-q", "-b", b, "main")
        _git(tmp_path, "commit", "-q", "--allow-empty", "-m", b)
    _git(tmp_path, "checkout", "-q", "main")
    monkeypatch.chdir(tmp_path)
    _git(tmp_path, "merge", "-q", "--no-ff", "-m", "m", "d")
    assert p.dev_commit(p.git_rev_parse) == _git(tmp_path, "rev-parse", "d")
    # main gains a hotfix that development lacks, then promotes development
    _git(tmp_path, "reset", "-q", "--hard", "HEAD^")
    (tmp_path / "f.txt").write_text("fix")
    _git(tmp_path, "add", "f.txt")
    _git(tmp_path, "commit", "-q", "-m", "hotfix")
    _git(tmp_path, "merge", "-q", "--no-ff", "-m", "m", "d")
    with pytest.raises(ValueError, match="differs from development tree"):
        p.dev_commit(p.git_rev_parse)
    # the same, after development took main back in: trees equal again
    _git(tmp_path, "reset", "-q", "--hard", "HEAD^")
    _git(tmp_path, "checkout", "-q", "d")
    _git(tmp_path, "merge", "-q", "--no-ff", "-m", "sync", "main")
    _git(tmp_path, "checkout", "-q", "main")
    _git(tmp_path, "merge", "-q", "--no-ff", "-m", "promote", "d")
    assert p.dev_commit(p.git_rev_parse) == _git(tmp_path, "rev-parse", "d")
    # octopus
    _git(tmp_path, "reset", "-q", "--hard", "HEAD^")
    _git(tmp_path, "merge", "-q", "--no-ff", "-m", "oct", "d", "e")
    with pytest.raises(ValueError, match="third parent"):
        p.dev_commit(p.git_rev_parse)


def test_git_is_ancestor_on_real_repo(tmp_path, monkeypatch):
    _git(tmp_path, "init", "-q", "-b", "main")
    _git(tmp_path, "commit", "-q", "--allow-empty", "-m", "a")
    a = _git(tmp_path, "rev-parse", "HEAD")
    _git(tmp_path, "checkout", "-q", "-b", "side")
    _git(tmp_path, "commit", "-q", "--allow-empty", "-m", "s")
    side = _git(tmp_path, "rev-parse", "HEAD")
    _git(tmp_path, "checkout", "-q", "main")
    _git(tmp_path, "commit", "-q", "--allow-empty", "-m", "b")
    monkeypatch.chdir(tmp_path)
    assert p.git_is_ancestor(a) and not p.git_is_ancestor(side)
    assert not p.git_is_ancestor("f" * 40)


def test_git_rev_parse_on_real_repos(tmp_path, monkeypatch):
    def git(*a):
        subprocess.run(  # noqa: S603
            ["git", "-c", "user.name=t", "-c", "user.email=t@e.com", *a],  # noqa: S607
            cwd=tmp_path,
            check=True,
            capture_output=True,
        )

    git("init", "-q", "-b", "main")
    git("commit", "-q", "--allow-empty", "-m", "a")
    monkeypatch.chdir(tmp_path)
    assert p.git_rev_parse("HEAD^2") is None  # not a merge
    git("checkout", "-q", "-b", "d")
    git("commit", "-q", "--allow-empty", "-m", "b")
    git("checkout", "-q", "main")
    git("commit", "-q", "--allow-empty", "-m", "c")
    git("merge", "-q", "--no-ff", "-m", "m", "d")
    assert p.dev_commit(p.git_rev_parse) == p.git_rev_parse("d")


def test_image_digest_and_same_digest():
    assert p.image_digest({"image_summary": {"digest": DIGEST}}) == DIGEST
    for bad in ({}, {"image_summary": {"digest": "latest"}}, {"image_summary": {}}):
        with pytest.raises(ValueError):
            p.image_digest(bad)
    p.same_digest(DIGEST, DIGEST)
    with pytest.raises(ValueError, match="differs"):
        p.same_digest(DIGEST, "sha256:" + "b" * 64)


def test_cli_exit_codes_and_outputs(tmp_path, monkeypatch, capsys):
    out = tmp_path / "out"
    monkeypatch.setenv("GITHUB_OUTPUT", str(out))
    f = tmp_path / "d.json"
    f.write_text(json.dumps({"image_summary": {"digest": DIGEST}}))
    assert p.main(["image-digest", str(f)]) == 0
    assert out.read_text() == f"digest={DIGEST}\n"
    assert p.main(["same-digest", DIGEST, "sha256:" + "b" * 64]) == 1
    assert "::error::" in capsys.readouterr().out
    f.write_text("{}")
    assert p.main(["image-digest", str(f)]) == 1


def test_config_names_the_prod_variables(monkeypatch, tmp_path, capsys):
    out = tmp_path / "out"
    monkeypatch.setenv("GITHUB_OUTPUT", str(out))
    for n in p.REQUIRED_VARS:
        monkeypatch.delenv(n, raising=False)
    assert p.main(["check-config"]) == 0
    err = capsys.readouterr().err
    for n in (
        "PROD_GCP_WIF_PROVIDER",
        "PROD_GCP_DEPLOYER_SA",
        "PROD_GCP_PROJECT_ID",
        "PROD_OWNER_EMAIL",
        "DEV_GCP_PROJECT_ID",
    ):
        assert n in err
    assert "configured=false" in out.read_text() and "deploy=false" in out.read_text()


def test_workflow_triggers_branch_guard_and_least_privilege():
    wf = load()
    on = wf.get("on") or wf[True]
    assert on["push"]["branches"] == ["main"] and "workflow_dispatch" in on
    assert wf["permissions"] == {"contents": "read"}
    assert list(wf["jobs"]) == ["deploy", "worker"]  # worker: issue #101 rollout
    job = wf["jobs"]["deploy"]
    assert job["if"] == "github.ref == 'refs/heads/main'"
    assert job["permissions"] == {"contents": "read", "id-token": "write"}
    assert job["environment"] == "prod"
    assert wf["concurrency"]["cancel-in-progress"] is False


def test_workflow_actions_pinned_like_dev_and_no_inline_expressions_in_run():
    steps = load()["jobs"]["deploy"]["steps"]
    dev_pins = {
        s["uses"] for s in load(DEV_WORKFLOW)["jobs"]["deploy"]["steps"] if "uses" in s
    }
    for s in steps:
        if "uses" in s:
            assert len(s["uses"].split("@")[1]) == 40, s["uses"]
            assert s["uses"] in dev_pins  # same SHAs as the verified dev workflow
        if "run" in s:
            assert "${{" not in s["run"], s.get("name")


def test_nothing_precedes_checkout_and_resolve_precedes_every_gcp_step():
    steps = load()["jobs"]["deploy"]["steps"]
    assert steps[0]["uses"].startswith("actions/checkout@")
    # promotion: two commits deep; hotfix: full history (ancestor proof)
    assert steps[0]["with"]["fetch-depth"] == "${{ env.HOTFIX_COMMIT == '' && 2 || 0 }}"
    assert steps[0]["with"]["persist-credentials"] is False
    assert steps[1]["id"] == "dev" and "dev-commit" in steps[1]["run"]
    assert steps[1]["if"] == "env.HOTFIX_COMMIT == ''"
    assert steps[2]["id"] == "hotfixcheck" and "hotfix-commit" in steps[2]["run"]
    assert steps[2]["if"] == "env.HOTFIX_COMMIT != ''"
    first_gcp = next(
        i for i, s in enumerate(steps) if "google-github-actions" in s.get("uses", "")
    )
    assert first_gcp > 2


def _build_command(job):
    """The buildx build command of a workflow, commit and context normalised."""
    for s in job["steps"]:
        run = s.get("run", "")
        if "buildx build" in run:
            cmd = run[run.index("docker buildx build") :]
            cmd = cmd[: cmd.index("\n", cmd.index("--metadata-file"))]
            cmd = cmd.replace("${GITHUB_SHA}", "${C}").replace("${HOTFIX}", "${C}")
            return cmd.replace('"$RUNNER_TEMP/hotfix-src"', ".").replace("\\\n", "")
    raise AssertionError("no build step")


def test_hotfix_build_command_is_the_dev_build_command():
    assert _build_command(load()["jobs"]["deploy"]) == _build_command(
        load(DEV_WORKFLOW)["jobs"]["deploy"]
    )


def test_only_the_hotfix_step_builds_and_the_dispatch_input_is_optional():
    wf = load()
    inp = (wf.get("on") or wf[True])["workflow_dispatch"]["inputs"]["hotfix_commit"]
    assert inp["required"] is False and inp["default"] == "" and inp["type"] == "string"
    steps = wf["jobs"]["deploy"]["steps"]
    builders = [s for s in steps if "buildx build" in s.get("run", "")]
    assert [s["id"] for s in builders] == ["hotfix"]
    assert "env.HOTFIX_COMMIT != ''" in builders[0]["if"]
    copy = next(s for s in steps if s.get("id") == "copy")
    assert "env.HOTFIX_COMMIT == ''" in copy["if"] and "buildx build" not in copy["run"]
    look = next(s for s in steps if s.get("id") == "devdigest")
    assert "env.HOTFIX_COMMIT == ''" in look["if"] and "verified-" in look["run"]
    # untrusted input only through the environment
    assert wf["jobs"]["deploy"]["env"]["HOTFIX_COMMIT"] == "${{ inputs.hotfix_commit }}"
    assert "inputs." not in "".join(s.get("run", "") for s in steps)


def test_dev_workflow_adds_the_verified_tag_after_the_shift_only():
    steps = load(DEV_WORKFLOW)["jobs"]["deploy"]["steps"]
    ids = [s.get("id") for s in steps]
    assert (
        ids.index("shift")
        < ids.index("verified")
        < ids.index(None, ids.index("verified"))
    )
    v = steps[ids.index("verified")]
    assert "tags add" in v["run"] and "verified-${GITHUB_SHA}" in v["run"]
    assert "${{" not in v["run"] and v["if"] == "steps.cfg.outputs.deploy == 'true'"
    # failures must not be swallowed; the job image changes only after the tag
    for s in steps[ids.index("shift") : ids.index("job") + 1]:
        assert "continue-on-error" not in s, s["name"]
        assert "always()" not in s.get("if", "") and "failure()" not in s.get("if", "")
    assert ids.index("shift") < ids.index("verified") < ids.index("job")
    assert "jobs update" in steps[ids.index("job")]["run"]
    assert "jobs update" not in steps[ids.index("shift")]["run"]
    assert load(DEV_WORKFLOW)["jobs"]["deploy"]["permissions"] == {
        "contents": "read",
        "id-token": "write",
    }


def test_workflow_promotion_never_builds_and_uses_prod_variables_only():
    text = WORKFLOW.read_text()
    assert text.count("buildx build") == 1  # the hotfix step only
    assert not re.search(r"docker build\b", text)
    assert "imagetools create" in text
    for n in ("WIF_PROVIDER", "DEPLOYER_SA", "PROJECT_ID", "OWNER_EMAIL"):
        assert f"vars.PROD_GCP_{n}" in text or f"vars.PROD_{n}" in text
    assert (
        "vars.DEV_GCP_WIF_PROVIDER" not in text
        and "vars.DEV_GCP_DEPLOYER_SA" not in text
    )
    assert "backend.hcl" in text and "TF_ENV: prod" in text
