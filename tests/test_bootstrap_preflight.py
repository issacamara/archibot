# ruff: noqa: S603, S607, E501
"""Tests of infra/bootstrap/guard/preflight.py (issue #134, AC-1 to AC-4).

Every failing rule has its own fixture tree: a copy of the real infra/bootstrap in a
throwaway git repository, mutated in the working tree. `denied` checks that the run
fails for the expected rule, so a test cannot pass for an unrelated reason. Rerun:

    python -m pytest tests/test_bootstrap_preflight.py
"""

import ast
import importlib.util
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "infra" / "bootstrap" / "guard" / "preflight.py"
BOOTSTRAP = ROOT / "infra" / "bootstrap"
WORKFLOW = ".github/workflows/bootstrap-apply.yml"

_spec = importlib.util.spec_from_file_location("bootstrap_preflight", SCRIPT)
assert _spec and _spec.loader
preflight = importlib.util.module_from_spec(_spec)
sys.modules["bootstrap_preflight"] = preflight
_spec.loader.exec_module(preflight)

GIT = [
    "git",
    "-c",
    "user.name=t",
    "-c",
    "user.email=t@example.com",
    "-c",
    "commit.gpgsign=false",
]


def sh(cwd, *cmd):
    return subprocess.run(
        cmd, cwd=cwd, check=True, capture_output=True, text=True
    ).stdout.strip()


def build_repo(path: Path, workflow: str | None = None) -> str:
    shutil.copytree(
        BOOTSTRAP,
        path / "infra" / "bootstrap",
        ignore=shutil.ignore_patterns("__pycache__"),
    )
    if workflow is not None:
        target = path / WORKFLOW
        target.parent.mkdir(parents=True)
        target.write_text(workflow)
    sh(path, "git", "init", "-q")
    sh(path, "git", "add", "-A")
    sh(path, *GIT, "commit", "-q", "-m", "fixture")
    return sh(path, "git", "rev-parse", "HEAD")


@pytest.fixture(scope="module")
def base(tmp_path_factory):
    path = tmp_path_factory.mktemp("base")
    return path, build_repo(path)


@pytest.fixture
def repo(base, tmp_path):
    src, commit = base
    dst = tmp_path / "r"
    shutil.copytree(src, dst, symlinks=True)
    return dst, commit


@pytest.fixture
def run(capsys):
    def go(root, commit, *extra, skip=True):
        argv = [f"--expected-commit={commit}", f"--repo-root={root}", *extra]
        if skip:
            argv.append("--skip-guard-tests")
        rc = preflight.main(argv)
        return rc, capsys.readouterr().out

    return go


def put(root: Path, rel: str, text: str | bytes) -> Path:
    path = root / "infra" / "bootstrap" / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    if isinstance(text, bytes):
        path.write_bytes(text)
    else:
        path.write_text(text)
    return path


def denied(run, repo, rule, **kw):
    root, commit = repo
    rc, out = run(root, commit, **kw)
    assert rc == 1, out
    assert f"FAIL [{rule}]" in out, out
    assert "RESULT: FAIL" in out
    assert "static checks: passed" not in out
    return out


def allowed(run, repo):
    root, commit = repo
    rc, out = run(root, commit)
    assert rc == 0, out
    assert "static checks: passed" in out
    return out


# AC-1
def test_clean_fixture_tree_passes(run, repo):
    allowed(run, repo)


DATA_CASES = {
    "external": 'data "external" "x" {\n  program = ["true"]\n}\n',
    "http": 'data "http" "x" {\n  url = "https://example.com"\n}\n',
    "external-spacing": 'data   \t "external"    "x"   {\n}\n',
    "external-unquoted": "data external x {\n}\n",
    "external-case": 'data "External" "x" {\n}\n',
    "external-escape": 'data "ext\\u0065rnal" "x" {\n}\n',
    "external-single-line": 'data "external" "x" { program = ["true"] }\n',
    "other-google-data": 'data "google_storage_bucket" "x" {\n  name = "b"\n}\n',
    "external-after-comments": '/* a */ # b\n// c\ndata "external" "x" {\n}\n',
    "external-no-labels": "data {\n}\n",
}


@pytest.mark.parametrize("name", DATA_CASES)
def test_data_source_outside_allowed_set_fails(run, repo, name):
    put(repo[0], "extra.tf", DATA_CASES[name])
    out = denied(
        run, repo, "data-source" if name != "external-no-labels" else "structure"
    )
    assert "extra.tf" in out


PROVISIONER_CASES = {
    "local-exec": 'resource "google_pubsub_topic" "x" {\n  name = "t"\n'
    '  provisioner "local-exec" {\n    command = "id"\n  }\n}\n',
    "remote-exec": 'resource "google_pubsub_topic" "x" {\n  provisioner "remote-exec" {\n  }\n}\n',
    "terraform_data": 'resource "terraform_data" "x" {\n  provisioner "local-exec" {\n  }\n}\n',
    "nested-in-block": 'resource "google_pubsub_topic" "x" {\n  a {\n    b {\n'
    '      provisioner "local-exec" {\n      }\n    }\n  }\n}\n',
    "single-line": 'resource "google_pubsub_topic" "x" {\n  provisioner "local-exec" { command = "id" }\n}\n',
    "uppercase": 'resource "google_pubsub_topic" "x" {\n  Provisioner "local-exec" {\n  }\n}\n',
    "in-main": None,
}


@pytest.mark.parametrize("name", PROVISIONER_CASES)
def test_provisioner_fails(run, repo, name):
    if name == "in-main":
        main = BOOTSTRAP / "main.tf"
        put(
            repo[0],
            "main.tf",
            main.read_text()
            + '\nresource "google_pubsub_topic" "p" {\n  provisioner "local-exec" {\n  }\n}\n',
        )
    else:
        put(repo[0], "extra.tf", PROVISIONER_CASES[name])
    denied(run, repo, "forbidden-construct")


@pytest.mark.parametrize(
    "path",
    [
        "terraform.tfvars",
        "terraform.tfvars.json",
        "Terraform.tfvars",
        "x.auto.tfvars",
        "x.auto.tfvars.json",
        "env/prod.auto.tfvars",
        "sub/terraform.tfvars",
    ],
)
def test_tfvars_files_fail(run, repo, path):
    put(repo[0], path, 'project_id = "x"\n')
    denied(run, repo, "tfvars")


@pytest.mark.parametrize(
    "path",
    [
        "override.tf",
        "main_override.tf",
        "x_override.tf",
        "override.tf.json",
        "a_override.tf.json",
        "sub/override.tf",
    ],
)
def test_override_files_fail(run, repo, path):
    content = "{}" if path.endswith(".json") else "# empty\n"
    put(repo[0], path, content)
    denied(run, repo, "override")


BACKEND_HCL = {
    "gcs": 'terraform {\n  backend "gcs" {\n    bucket = "b"\n  }\n}\n',
    "local": 'terraform {\n  backend "local" {}\n}\n',
    "uppercase": 'terraform {\n  Backend "gcs" {}\n}\n',
    "cloud": 'terraform {\n  cloud {\n    organization = "o"\n  }\n}\n',
    "single-line": 'terraform { backend "gcs" { bucket = "b" } }\n',
    "after-comment": '# one\n/* two */ terraform {\n  /* x */ backend "gcs" {}\n}\n',
}


@pytest.mark.parametrize("name", BACKEND_HCL)
def test_backend_block_in_hcl_fails(run, repo, name):
    put(repo[0], "extra.tf", BACKEND_HCL[name])
    denied(
        run,
        repo,
        # a single-line nested block is not valid HCL: the parser fails closed
        "forbidden-construct" if name != "single-line" else "parse",
    )


def test_backend_block_in_versions_tf_fails(run, repo):
    root, _ = repo
    text = (
        (BOOTSTRAP / "versions.tf")
        .read_text()
        .replace(
            "terraform {\n",
            'terraform {\n  backend "gcs" {\n    bucket = "b"\n  }\n',
            1,
        )
    )
    put(root, "versions.tf", text)
    denied(run, repo, "forbidden-construct")


def test_backend_block_in_json_fails(run, repo):
    put(
        repo[0], "extra.tf.json", '{"terraform": {"backend": {"gcs": {"bucket": "b"}}}}'
    )
    denied(run, repo, "forbidden-construct")
    put(repo[0], "extra.tf.json", '{"terraform": [{"cloud": {"organization": "o"}}]}')
    denied(run, repo, "structure")


MODULE_HCL = {
    "plain": 'module "m" {\n  source = "./x"\n}\n',
    "remote": 'module "m" {\n  source = "git::https://example.com/x.git"\n}\n',
    "uppercase": 'MODULE "m" {\n}\n',
    "spacing": 'module\t   "m"    {\n}\n',
    "after-comment": '/* c */ module "m" {\n}\n',
    "split-label-line": 'module "m"\n{\n}\n',
    "unquoted": "module m {\n}\n",
    "single-line": 'module "m" { source = "./x" }\n',
}


@pytest.mark.parametrize("name", MODULE_HCL)
def test_module_call_in_hcl_fails(run, repo, name):
    put(repo[0], "extra.tf", MODULE_HCL[name])
    out = denied(
        run, repo, "forbidden-construct" if name != "split-label-line" else "parse"
    )
    assert "extra.tf" in out


def test_module_call_in_json_fails(run, repo):
    put(repo[0], "extra.tf.json", '{"module": {"m": {"source": "./x"}}}')
    out = denied(run, repo, "forbidden-construct")
    assert "module call" in out


PROVIDER_HCL = {
    "extra-required": 'terraform {\n  required_providers {\n    random = {\n      source = "hashicorp/random"\n    }\n  }\n}\n',
    "extra-required-string": 'terraform {\n  required_providers {\n    random = "~> 3.0"\n  }\n}\n',
    "provider-block": 'provider "aws" {\n}\n',
    "google-beta-block": 'provider "google-beta" {\n}\n',
    "implicit-resource": 'resource "random_id" "x" {\n  byte_length = 4\n}\n',
    "builtin-terraform-data": 'resource "terraform_data" "x" {\n}\n',
    "provider-attr": 'resource "google_pubsub_topic" "x" {\n  provider = google-beta\n}\n',
    "function-other-provider": 'locals {\n  x = provider::aws::arn_parse("a")\n}\n',
    "wrong-source": 'terraform {\n  required_providers {\n    google = {\n      source = "evil/google"\n    }\n  }\n}\n',
    "no-label": "provider {\n}\n",
}


@pytest.mark.parametrize("name", PROVIDER_HCL)
def test_provider_set_difference_fails(run, repo, name):
    put(repo[0], "extra.tf", PROVIDER_HCL[name])
    denied(run, repo, "provider-set")


def test_versions_tf_with_changed_source_fails(run, repo):
    text = (
        (BOOTSTRAP / "versions.tf")
        .read_text()
        .replace("hashicorp/google", "evil/google")
    )
    put(repo[0], "versions.tf", text)
    denied(run, repo, "provider-set")


def test_versions_tf_without_required_providers_fails(run, repo):
    put(repo[0], "versions.tf", 'provider "google" {\n  project = var.project_id\n}\n')
    denied(run, repo, "provider-set")


def test_lock_file_with_extra_provider_fails(run, repo):
    lock = BOOTSTRAP / ".terraform.lock.hcl"
    extra = '\nprovider "registry.terraform.io/hashicorp/random" {\n  version = "3.6.0"\n}\n'
    put(repo[0], ".terraform.lock.hcl", lock.read_text() + extra)
    denied(run, repo, "provider-set")


def test_missing_lock_file_fails(run, repo):
    (repo[0] / "infra" / "bootstrap" / ".terraform.lock.hcl").unlink()
    denied(run, repo, "provider-set")


PROVIDER_JSON = {
    "provider-block": '{"provider": {"aws": {}}}',
    "required": '{"terraform": {"required_providers": {"random": {"source": "hashicorp/random"}}}}',
    "resource-type": '{"resource": {"random_id": {"x": {"byte_length": 4}}}}',
}


@pytest.mark.parametrize("name", PROVIDER_JSON)
def test_provider_set_difference_in_json_fails(run, repo, name):
    put(repo[0], "extra.tf.json", PROVIDER_JSON[name])
    denied(run, repo, "provider-set")


def test_data_external_and_provisioner_in_json_fail(run, repo):
    put(
        repo[0], "extra.tf.json", '{"data": {"external": {"x": {"program": ["true"]}}}}'
    )
    denied(run, repo, "data-source")
    put(
        repo[0],
        "extra.tf.json",
        '{"resource": {"google_pubsub_topic": {"x": {"provisioner": [{"local-exec": {"command": "id"}}]}}}}',
    )
    denied(run, repo, "forbidden-construct")


JSON_SMUGGLE = {
    "unknown-top-level": '{"import": {"to": "x"}}',
    "invalid-json": '{"locals": ',
    "duplicate-keys": '{"locals": {"a": 1}, "locals": {"b": 2}}',
    "nan": '{"locals": {"a": NaN}}',
    "not-an-object": "[]",
    "bad-shape": '{"resource": "x"}',
    "terraform-extra-key": '{"terraform": {"experiments": ["x"]}}',
}


@pytest.mark.parametrize("name", JSON_SMUGGLE)
def test_tf_json_oddities_fail_closed(run, repo, name):
    put(repo[0], "extra.tf.json", JSON_SMUGGLE[name])
    out = denied(
        run,
        repo,
        "structure"
        if name in ("unknown-top-level", "terraform-extra-key")
        else "parse",
    )
    assert "extra.tf.json" in out


@pytest.mark.parametrize(
    "path", [".terraformrc", "terraform.rc", "sub/.terraformrc", "Terraform.RC"]
)
def test_cli_config_files_fail(run, repo, path):
    put(repo[0], path, "disable_checkpoint = true\n")
    denied(run, repo, "cli-config")


@pytest.mark.parametrize(
    "path",
    [
        ".terraform/modules/modules.json",
        ".terraform/providers/x",
        ".terraform/terraform.tfstate",
        "sub/.terraform/x",
        ".terraform.d/plugins/x",
    ],
)
def test_dot_terraform_content_fails(run, repo, path):
    put(repo[0], path, "{}")
    denied(run, repo, "committed-content")


def test_symlink_to_file_outside_fails(run, repo, tmp_path):
    outside = tmp_path / "outside.tf"
    outside.write_text('module "m" {\n}\n')
    link = repo[0] / "infra" / "bootstrap" / "linked.tf"
    link.symlink_to(outside)
    denied(run, repo, "symlink")


def test_symlink_to_directory_outside_fails(run, repo, tmp_path):
    outside = tmp_path / "outdir"
    outside.mkdir()
    (outside / "a.tf").write_text("# x\n")
    (repo[0] / "infra" / "bootstrap" / "linkdir").symlink_to(
        outside, target_is_directory=True
    )
    denied(run, repo, "symlink")


def test_symlink_inside_tree_and_dangling_fail(run, repo):
    root = repo[0] / "infra" / "bootstrap"
    (root / "alias.tf").symlink_to(root / "main.tf")
    denied(run, repo, "symlink")
    (root / "alias.tf").unlink()
    (root / "dangling.tf").symlink_to(root / "missing.tf")
    denied(run, repo, "symlink")


def test_bootstrap_directory_symlink_fails(run, tmp_path):
    real = tmp_path / "real"
    real.mkdir()
    commit = build_repo(real)
    moved = real / "infra" / "bootstrap"
    target = tmp_path / "elsewhere"
    shutil.move(str(moved), str(target))
    moved.symlink_to(target, target_is_directory=True)
    rc, out = run(real, commit)
    assert rc == 1 and "FAIL [symlink]" in out


def test_missing_bootstrap_directory_fails(run, repo):
    shutil.rmtree(repo[0] / "infra" / "bootstrap")
    rc, out = run(repo[0], repo[1])
    # the tree id cannot be read from the commit either way: fails closed before the scan
    assert rc == 1 or "FAIL" in out


# Evasions that must NOT hide a construct (the tokenizer reads Terraform lexically).
FAIL_EVASIONS = {
    "heredoc-then-module": 'locals {\n  a = <<EOT\nhello\nEOT\n}\nmodule "m" {\n}\n',
    "string-then-module": 'locals {\n  a = "x"\n}\nmodule "m" {\n}\n',
    "interp-quote-then-module": 'locals {\n  a = "${ "}" }"\n}\nmodule "m" {\n}\n',
    "indented-heredoc-then-module": 'locals {\n  a = <<-EOT\n    hello\n    EOT\n}\nmodule "m" {\n}\n',
    "comment-end-then-module": '/* a\n b */ module "m" {\n}\n',
    "hash-comment-then-module": '# x\nmodule "m" {\n}\n',
    "slash-comment-then-module": '// x\nmodule "m" {\n}\n',
    "nested-block-backend": 'terraform {\n  required_providers {\n  }\n  backend "gcs" {\n  }\n}\n',
    "provisioner-inside-interp-heredoc": 'locals {\n  a = <<EOT\n${"x"}\nEOT\n}\nresource "google_pubsub_topic" "x" {\n  provisioner "local-exec" {\n  }\n}\n',
    "escaped-quote-then-data": 'locals {\n  a = "q\\" "\n}\ndata "external" "x" {\n}\n',
    "dollar-escape-then-module": 'locals {\n  a = "$${"\n}\nmodule "m" {\n}\n',
}


@pytest.mark.parametrize("name", FAIL_EVASIONS)
def test_lexical_evasions_do_not_hide_constructs(run, repo, name):
    put(repo[0], "extra.tf", FAIL_EVASIONS[name])
    rc, out = run(repo[0], repo[1])
    assert rc == 1, out
    assert "extra.tf" in out


LEXICAL_ERRORS = {
    "unterminated-heredoc": "locals {\n  a = <<EOT\nhello\n}\n",
    "unterminated-comment": "/* never closed\nlocals {}\n",
    "unterminated-string": 'locals {\n  a = "abc\n}\n',
    "unterminated-interpolation": 'locals {\n  a = "${ foo"\n}\n',
    "unbalanced-close": "}\n",
    "unbalanced-open": "locals {\n  a = 1\n",
    "bom": "\ufefflocals {}\n",
    "cyrillic-identifier": 'modulе "m" {\n}\n',
    "invisible-char": "locals {\u200b}\n",
    "nul-byte": 'locals {}\n\x00module "m" {\n}\n',
    "bad-escape": 'locals {\n  a = "\\q"\n}\n',
    "bad-unicode-escape": 'locals {\n  a = "\\u00zz"\n}\n',
    "junk-after-block": 'locals {\n  a = 1\n} module "m" {\n}\n',
    "backtick": "locals {\n  a = `x`\n}\n",
    "top-level-attribute": "a = 1\n",
    "import-block": 'import {\n  to = google_pubsub_topic.x\n  id = "x"\n}\n',
    "unknown-top-level": "removed {\n}\n",
}


@pytest.mark.parametrize("name", LEXICAL_ERRORS)
def test_unparseable_or_unknown_content_fails_closed(run, repo, name):
    data = LEXICAL_ERRORS[name]
    put(
        repo[0],
        "extra.tf",
        data.encode() if "\x00" in data or data.startswith("\ufeff") else data,
    )
    rc, out = run(repo[0], repo[1])
    assert rc == 1, out
    assert "extra.tf" in out and "static checks: passed" not in out


def test_non_utf8_file_fails_closed(run, repo):
    put(repo[0], "extra.tf", b"locals {}\n\xff\xfe\n")
    denied(run, repo, "parse")


# Words in comments, strings and heredocs are not constructs: no false failure.
PASS_CONTENT = {
    "hash-comment": '# data "external" "x" {\n# module "m" {\n# provisioner "local-exec" {\nlocals {}\n',
    "slash-comment": '// backend "gcs" {\nlocals {}\n',
    "block-comment": '/*\nmodule "m" {\nbackend "gcs" {\ndata "http" "x" {\n*/\nlocals {}\n',
    "heredoc": 'locals {\n  doc = <<EOT\ndata "external" "x" {\nmodule "m" {\nprovisioner "local-exec" {\nEOT\n}\n',
    "indented-heredoc": 'locals {\n  doc = <<-EOT\n    module "m" {\n    EOT\n}\n',
    "string": 'locals {\n  s = "module \\"m\\" { backend }"\n}\n',
    "string-with-hash-and-slash": 'locals {\n  s = "http://a # b /* c"\n}\n',
    "interpolation-with-braces": 'locals {\n  s = "a ${ { k = "}" }.k } b"\n}\n',
    "tab-and-crlf": "locals {\r\n\ta = 1\r\n}\r\n",
    "multi-line-list": 'locals {\n  a = [\n    "x",\n    "y",\n  ]\n}\n',
    "allowed-data": 'data "google_project" "other" {\n  project_id = "p"\n}\n',
}


@pytest.mark.parametrize("name", PASS_CONTENT)
def test_comments_strings_and_heredocs_are_not_constructs(run, repo, name):
    put(repo[0], "extra.tf", PASS_CONTENT[name])
    allowed(run, repo)


def test_tftest_files_are_checked_for_constructs(run, repo):
    put(
        repo[0],
        "tests/extra.tftest.hcl",
        'run "r" {\n  module {\n    source = "./x"\n  }\n}\n',
    )
    denied(run, repo, "forbidden-construct")
    put(repo[0], "tests/extra.tftest.hcl", 'mock_provider "aws" {\n}\n')
    denied(run, repo, "provider-set")


def test_every_rule_failure_prints_each_violation_and_is_bounded(run, repo):
    for i in range(150):
        put(repo[0], f"m{i}.tf", 'module "m" {\n}\n')
    rc, out = run(repo[0], repo[1])
    assert rc == 1
    assert out.count("\nFAIL [") == preflight.MAX_VIOLATIONS + 1
    assert "[truncated]" in out


# AC-2
def test_correct_expected_commit_passes(run, repo):
    rc, out = run(repo[0], repo[1])
    assert rc == 0, out
    assert f"HEAD equals expected_commit {repo[1]}" in out


def _variants(good):
    flip = ("0" if good[0] != "0" else "1") + good[1:]
    return {
        "other-valid-sha": flip,
        "short-7": good[:7],
        "short-39": good[:39],
        "long-41": good + "0",
        "uppercase": good.upper(),
        "mixed-case": good[:20] + good[20:].upper(),
        "non-hex-40": "g" * 40,
        "branch-name": "HEAD",
        "branch-development": "development",
        "empty": "",
        "trailing-newline": good + "\n",
        "leading-space": " " + good,
        "option-injection": "--output=/tmp/x",
        "option-with-sha": "-" + good[1:],
        "command-substitution": "$(id)",
        "shell-metachar": good[:30] + ";id;" + good[34:],
        "rev-expression": "HEAD~0",
        "ref-with-sha-suffix": "refs/heads/main",
        "unicode-digits": "\uff10" * 40,
        "sha-plus-nul": good + "\x00",
    }


def test_invalid_expected_commit_variants_fail(repo, monkeypatch, capsys):
    root, good = repo

    def boom(*a, **k):  # no subprocess may start for an invalid value
        raise AssertionError("subprocess started for an invalid expected_commit")

    monkeypatch.setattr(preflight.subprocess, "run", boom)
    for name, value in _variants(good).items():
        if name == "other-valid-sha":
            continue
        rc = preflight.main(
            [f"--expected-commit={value}", f"--repo-root={root}", "--skip-guard-tests"]
        )
        out = capsys.readouterr().out
        assert rc == 1, name
        assert "FAIL [expected-commit]" in out, name
        assert "input not echoed" in out
        assert value == "" or value not in out, name


def test_valid_but_wrong_commit_fails_without_scanning(run, repo):
    root, good = repo
    wrong = _variants(good)["other-valid-sha"]
    rc, out = run(root, wrong)
    assert rc == 1
    assert "FAIL [expected-commit]" in out and f"expected {wrong}" in out
    assert "AUDIT VALUES" not in out and "static checks" not in out


def test_head_that_moved_fails(run, repo):
    root, good = repo
    sh(root, *GIT, "commit", "-q", "--allow-empty", "-m", "next")
    rc, out = run(root, good)
    assert rc == 1 and "FAIL [expected-commit]" in out
    new_head = sh(root, "git", "rev-parse", "HEAD")
    rc, _ = run(root, new_head)
    assert rc == 0


def test_cli_invocation_exit_codes(repo):
    root, good = repo
    base = [sys.executable, str(SCRIPT), f"--repo-root={root}", "--skip-guard-tests"]
    ok = subprocess.run(
        [*base, f"--expected-commit={good}"], capture_output=True, text=True
    )
    assert ok.returncode == 0, ok.stdout + ok.stderr
    bad = subprocess.run(
        [*base, f"--expected-commit={good[:7]}"], capture_output=True, text=True
    )
    assert bad.returncode == 1
    missing = subprocess.run(base, capture_output=True, text=True)
    assert missing.returncode == 2
    optlike = subprocess.run(
        [*base, "--expected-commit", "-x"], capture_output=True, text=True
    )
    assert optlike.returncode == 2


def test_source_never_uses_shell_eval_or_exec():
    source = SCRIPT.read_text()
    banned_names = {"eval", "exec", "compile", "__import__"}
    banned_attrs = {"system", "popen", "popen2", "spawnl", "execv", "execvp"}
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Call):
            func = node.func
            if isinstance(func, ast.Name):
                assert func.id not in banned_names
            if isinstance(func, ast.Attribute):
                assert func.attr not in banned_attrs
            for kw in node.keywords:
                assert not (
                    kw.arg == "shell" and getattr(kw.value, "value", None) is True
                )
    for module in ("socket", "urllib", "http", "requests", "httpx"):
        assert not re.search(rf"^\s*(import|from)\s+{module}\b", source, re.M)


# AC-3
def test_audit_values_are_printed_and_labelled_not_a_control(run, repo):
    root, good = repo
    rc, out = run(root, good)
    assert rc == 0
    tree = sh(root, "git", "rev-parse", "HEAD:infra/bootstrap")
    assert f"audit tree infra/bootstrap: {tree}" in out
    label = out.index("AUDIT VALUES")
    assert "NOT a control" in out[label:]
    assert out.index("NOT a control") < out.index(tree)
    assert "owner comparing the commit SHA" in out


def test_workflow_absent_is_reported_and_does_not_fail_by_default(run, repo):
    root, good = repo
    rc, out = run(root, good)
    assert rc == 0
    assert f"audit blob {WORKFLOW}: ABSENT" in out and "issue #135" in out


def test_require_workflow_fails_when_absent(run, repo):
    rc, out = run(repo[0], repo[1], "--require-workflow")
    assert rc == 1 and "FAIL [workflow]" in out


def test_workflow_blob_is_printed_when_present(run, tmp_path):
    commit = build_repo(tmp_path, workflow="name: x\non: workflow_dispatch\n")
    blob = sh(tmp_path, "git", "rev-parse", f"HEAD:{WORKFLOW}")
    rc, out = run(tmp_path, commit)
    assert rc == 0 and f"audit blob {WORKFLOW}: {blob}" in out
    rc, out = run(tmp_path, commit, "--require-workflow")
    assert rc == 0 and blob in out


def test_workflow_that_is_a_symlink_in_git_fails_closed(run, tmp_path):
    shutil.copytree(
        BOOTSTRAP,
        tmp_path / "infra" / "bootstrap",
        ignore=shutil.ignore_patterns("__pycache__"),
    )
    wf = tmp_path / WORKFLOW
    wf.parent.mkdir(parents=True)
    wf.symlink_to("../../README.md")
    sh(tmp_path, "git", "init", "-q")
    sh(tmp_path, "git", "add", "-A")
    sh(tmp_path, *GIT, "commit", "-q", "-m", "x")
    commit = sh(tmp_path, "git", "rev-parse", "HEAD")
    rc, out = run(tmp_path, commit)
    assert rc == 1 and "FAIL [audit-values]" in out


def test_audit_values_do_not_change_the_result(run, repo):
    # They are printed, never compared: only the commit and the static checks decide.
    root, good = repo
    rc1, _ = run(root, good)
    put(root, "extra.tf", "# harmless comment\nlocals {}\n")
    rc2, _ = run(root, good)
    assert rc1 == rc2 == 0


# guard tests
def _guard_test_repo(tmp_path, body):
    commit = build_repo(tmp_path)
    tests = tmp_path / "tests"
    tests.mkdir()
    (tests / "test_bootstrap_guard.py").write_text(body)
    return commit


def test_guard_unit_tests_run_and_pass(run, tmp_path):
    commit = _guard_test_repo(tmp_path, "def test_ok():\n    assert True\n")
    rc, out = run(tmp_path, commit, skip=False)
    assert rc == 0, out
    assert "guard unit tests: passed" in out and "RESULT: PASS" in out
    assert not list((tmp_path / "tests").glob("__pycache__"))  # no bytecode written


def test_failing_guard_unit_tests_fail_the_run(run, tmp_path):
    commit = _guard_test_repo(tmp_path, "def test_bad():\n    assert False\n")
    rc, out = run(tmp_path, commit, skip=False)
    assert rc == 1 and "FAIL [guard-tests]" in out


def test_missing_guard_unit_tests_fail_the_run(run, repo):
    rc, out = run(repo[0], repo[1], skip=False)
    assert rc == 1 and "FAIL [guard-tests]" in out and "not found" in out


def test_guard_unit_tests_time_out(run, tmp_path, monkeypatch):
    monkeypatch.setattr(preflight, "GUARD_TESTS_TIMEOUT", 1)
    commit = _guard_test_repo(
        tmp_path, "import time\n\ndef test_slow():\n    time.sleep(30)\n"
    )
    rc, out = run(tmp_path, commit, skip=False)
    assert rc == 1 and "timed out" in out


def test_guard_unit_tests_do_not_run_after_a_static_failure(run, tmp_path):
    commit = _guard_test_repo(
        tmp_path, "def test_ok():\n    open('ran', 'w').write('x')\n"
    )
    put(tmp_path, "extra.tf", 'module "m" {\n}\n')
    rc, out = run(tmp_path, commit, skip=False)
    assert rc == 1 and "guard unit tests: NOT RUN" in out
    assert not (tmp_path / "ran").exists()


def test_skipping_guard_tests_is_visible_in_the_result(run, repo):
    rc, out = run(repo[0], repo[1])
    assert rc == 0 and "SKIPPED" in out and "RESULT: PASS (guard tests skipped)" in out


def test_guard_command_is_fixed():
    src = SCRIPT.read_text()
    # The only argument that varies is the interpreter path; the target is a constant.
    assert 'GUARD_TESTS_REL = "tests/test_bootstrap_guard.py"' in src
    assert "shell=False" in src


# AC-4
def test_current_infra_bootstrap_passes_static_checks():
    rep = preflight.Report()
    preflight.scan_tree(BOOTSTRAP, rep)
    assert rep.violations == []


def test_current_infra_bootstrap_has_no_backend_override_or_module():
    text = "\n".join(p.read_text() for p in BOOTSTRAP.rglob("*.tf"))
    assert not re.search(r"^\s*(backend|module|provisioner)\b", text, re.M)
    names = [p.name for p in BOOTSTRAP.rglob("*") if p.is_file()]
    assert not [
        n for n in names if n.endswith("override.tf") or n.endswith("override.tf.json")
    ]
    assert not [
        n for n in names if n.startswith("terraform.tfvars") or ".auto.tfvars" in n
    ]
    assert not list(BOOTSTRAP.rglob(".terraform"))


def test_documented_command_passes_on_the_repository():
    head = sh(ROOT, "git", "rev-parse", "HEAD")
    proc = subprocess.run(
        [
            sys.executable,
            str(SCRIPT),
            f"--expected-commit={head}",
            "--skip-guard-tests",
        ],
        capture_output=True,
        text=True,
        cwd=ROOT,
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert "static checks: passed" in proc.stdout
    assert "NOT a control" in proc.stdout
    assert re.search(r"audit tree infra/bootstrap: [0-9a-f]{40}", proc.stdout)


@pytest.mark.skipif(
    os.environ.get("BOOTSTRAP_PREFLIGHT_SKIP_FULL") == "1",
    reason="the full run includes the guard unit tests (a few seconds)",
)
def test_full_run_on_the_repository_including_guard_tests():
    head = sh(ROOT, "git", "rev-parse", "HEAD")
    proc = subprocess.run(
        [sys.executable, str(SCRIPT), f"--expected-commit={head}"],
        capture_output=True,
        text=True,
        cwd=ROOT,
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert "guard unit tests: passed" in proc.stdout and "RESULT: PASS" in proc.stdout


# Run identity: GITHUB_WORKFLOW_SHA, GITHUB_SHA and expected_commit are identical (issue #164)
GOOD = "a" * 40
OTHER = "b" * 40


def _identity_env(monkeypatch, workflow=GOOD, sha=GOOD):
    for name, value in (("GITHUB_WORKFLOW_SHA", workflow), ("GITHUB_SHA", sha)):
        if value is None:
            monkeypatch.delenv(name, raising=False)
        else:
            monkeypatch.setenv(name, value)


def test_run_identity_match_returns_none():
    env = {"GITHUB_WORKFLOW_SHA": GOOD, "GITHUB_SHA": GOOD}
    assert preflight.check_run_identity(GOOD, env) is None


@pytest.mark.parametrize(
    ("expected", "workflow", "sha"),
    [
        (OTHER, GOOD, GOOD),  # expected_commit differs
        (GOOD, OTHER, GOOD),  # workflow sha differs (for example the stub on main)
        (GOOD, GOOD, OTHER),  # run sha differs
        (GOOD, OTHER, OTHER),
    ],
)
def test_run_identity_mismatch_fails(expected, workflow, sha):
    msg = preflight.check_run_identity(
        expected, {"GITHUB_WORKFLOW_SHA": workflow, "GITHUB_SHA": sha}
    )
    assert msg is not None and msg.startswith("FAIL [run-identity]")
    assert "must be identical" in msg


@pytest.mark.parametrize(
    "bad",
    [
        "",
        GOOD.upper(),
        GOOD[:39],
        GOOD[:7],
        GOOD + "a",
        "g" * 40,
        GOOD + "\n",
        " " + GOOD,
    ],
)
@pytest.mark.parametrize("which", ["expected", "workflow", "sha"])
def test_run_identity_empty_uppercase_short_nonhex_fail(bad, which):
    expected, workflow, sha = GOOD, GOOD, GOOD
    if which == "expected":
        expected = bad
    elif which == "workflow":
        workflow = bad
    else:
        sha = bad
    msg = preflight.check_run_identity(
        expected, {"GITHUB_WORKFLOW_SHA": workflow, "GITHUB_SHA": sha}
    )
    assert msg is not None and "malformed" in msg
    assert bad == "" or bad.strip() not in msg


def test_run_identity_missing_env_fails():
    assert "GITHUB_SHA" in preflight.check_run_identity(
        GOOD, {"GITHUB_WORKFLOW_SHA": GOOD}
    )
    assert "GITHUB_WORKFLOW_SHA" in preflight.check_run_identity(
        GOOD, {"GITHUB_SHA": GOOD}
    )
    assert preflight.check_run_identity(GOOD, {}) is not None


def test_run_identity_through_main_passes_and_runs_before_other_checks(
    run, repo, monkeypatch
):
    root, commit = repo
    _identity_env(monkeypatch, commit, commit)
    rc, out = run(root, commit, "--require-run-identity")
    assert rc == 0, out
    assert out.index("run identity:") < out.index("commit: HEAD equals")


@pytest.mark.parametrize(
    ("workflow", "sha"),
    [(OTHER, None), (None, OTHER), ("", ""), (None, None), ("ABC", "ABC")],
)
def test_run_identity_through_main_fails_closed(run, repo, monkeypatch, workflow, sha):
    root, commit = repo
    _identity_env(
        monkeypatch,
        workflow if workflow is not None else None,
        sha if sha is not None else None,
    )
    rc, out = run(root, commit, "--require-run-identity")
    assert rc == 1, out
    assert "FAIL [run-identity]" in out and "RESULT: FAIL" in out
    assert "AUDIT VALUES" not in out and "static checks" not in out


def test_run_identity_main_mismatch_with_zero_commit_dry_run(run, repo, monkeypatch):
    root, commit = repo
    _identity_env(monkeypatch, commit, commit)
    rc, out = run(root, "0" * 40, "--require-run-identity")
    assert rc == 1
    assert "FAIL [run-identity]" in out and "must be identical" in out


def test_run_identity_not_checked_without_the_flag(run, repo, monkeypatch):
    root, commit = repo
    _identity_env(monkeypatch, None, None)
    rc, out = run(root, commit)
    assert rc == 0 and "run identity" not in out
