# ruff: noqa: E501, S603  (long YAML fixture strings; fixed argv, no untrusted input)
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import check_bootstrap_workflows as cbw  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
WF = ".github/workflows/other.yml"
APPLY = ".github/workflows/bootstrap-apply.yml"

DISPATCH_CHOICE = """
on:
  workflow_dispatch:
    inputs:
      environment:
        type: choice
        options: [dev, prod]
"""


def job(env_line="", extra=""):
    return f"""
jobs:
  j:
    runs-on: ubuntu-latest
{env_line}
    steps:
      - run: echo hi
{extra}
"""


def wf(on=DISPATCH_CHOICE, env_line="", extra=""):
    return "name: t\n" + on + job(env_line, extra)


def run(text, path=WF):
    return cbw.check_text(path, text)


def test_plain_workflow_passes():
    assert run(wf(env_line="    environment: dev")) == []


def test_exception_passes():
    text = wf(env_line="    environment: ${{ inputs.environment }}")
    assert run(text) == []


def test_exception_whitespace_variant_passes():
    assert run(wf(env_line="    environment: ${{inputs.environment}}")) == []


def test_exception_in_mapping_passes():
    text = wf(env_line="    environment:\n      name: ${{ inputs.environment }}")
    assert run(text) == []


def test_string_input_fails():
    on = "on:\n  workflow_dispatch:\n    inputs:\n      environment:\n        type: string\n"
    assert run(wf(on, "    environment: ${{ inputs.environment }}"))


def test_missing_input_fails():
    on = "on:\n  workflow_dispatch:\n"
    assert run(wf(on, "    environment: ${{ inputs.environment }}"))


def test_options_outside_dev_prod_fail():
    on = DISPATCH_CHOICE.replace("[dev, prod]", "[dev, prod, bootstrap-dev]")
    assert run(wf(on, "    environment: ${{ inputs.environment }}"))
    on = DISPATCH_CHOICE.replace("[dev, prod]", "[dev, staging]")
    assert run(wf(on, "    environment: ${{ inputs.environment }}"))


def test_subset_of_options_passes():
    on = DISPATCH_CHOICE.replace("[dev, prod]", "[dev]")
    assert run(wf(on, "    environment: ${{ inputs.environment }}")) == []


def test_other_trigger_input_fails():
    on = "on:\n  pull_request:\n"
    assert run(wf(on, "    environment: ${{ inputs.environment }}"))


def test_workflow_call_input_fails():
    on = (
        "on:\n  workflow_call:\n    inputs:\n      environment:\n        type: string\n"
    )
    assert run(wf(on, "    environment: ${{ inputs.environment }}"))


def test_other_expressions_fail():
    for expr in (
        "${{ github.event.inputs.environment }}",
        "${{ vars.TARGET }}",
        "${{ inputs.environment }}-x",
        "${{ format('{0}', inputs.environment) }}",
        "${{ Inputs.environment }}",
    ):
        assert run(wf(env_line=f"    environment: {expr}")), expr


def test_bootstrap_dev_literal_fails_in_any_case():
    for name in ("bootstrap-dev", "Bootstrap-Dev", "BOOTSTRAP-DEV"):
        assert run(wf(env_line=f"    environment: {name}")), name


def test_bootstrap_dev_mapping_fails():
    text = wf(
        env_line="    environment:\n      name: bootstrap-dev\n      url: https://x"
    )
    assert run(text)


def test_mapping_without_name_fails():
    assert run(wf(env_line="    environment:\n      url: https://x"))


def test_bootstrap_dev_in_run_and_with_fails():
    assert run(wf(extra="      - run: echo bootstrap-dev"))
    assert run(wf(extra="      - uses: ./x\n        with:\n          e: BOOTSTRAP-DEV"))


def test_comment_does_not_false_positive():
    text = "# mentions bootstrap-dev and secrets.BOOTSTRAP_SA_KEY\n" + wf(
        env_line="    environment: dev  # not bootstrap-dev"
    )
    assert run(text) == []


def test_secret_references_fail_in_any_context():
    refs = (
        "${{ secrets.BOOTSTRAP_SA_KEY }}",
        "${{secrets.BOOTSTRAP_SA_KEY}}",
        "${{ secrets . BOOTSTRAP_SA_KEY }}",
        "${{ secrets.bootstrap_sa_key }}",
        "${{ secrets['BOOTSTRAP_SA_KEY'] }}",
        '${{ secrets["BOOTSTRAP_BILLING"] }}',
    )
    for ref in refs:
        assert run(
            wf(extra=f"      - run: echo x\n        env:\n          K: {ref}")
        ), ref
        assert run(wf(extra=f"      - uses: ./a\n        with:\n          k: {ref}")), (
            ref
        )
        assert run(wf(extra=f"      - run: echo '{ref}'")), ref
        assert run(wf(env_line=f"    env:\n      K: {ref}")), ref


def test_dynamic_secret_access_fails():
    assert run(
        wf(extra="      - run: echo ${{ secrets[format('BOOTSTRAP_{0}', 'X')] }}")
    )
    assert run(wf(extra="      - run: echo ${{ toJSON(secrets) }}"))


def test_unrelated_secret_passes():
    assert run(wf(extra="      - run: echo ${{ secrets.GITHUB_TOKEN }}")) == []


def test_secrets_inherit_in_caller_fails():
    for value in ("inherit", "Inherit"):
        text = f"on: push\njobs:\n  c:\n    uses: ./.github/workflows/r.yml\n    secrets: {value}\n"
        assert run(text), value


def test_caller_with_explicit_secrets_passes():
    text = "on: push\njobs:\n  c:\n    uses: ./.github/workflows/r.yml\n    secrets:\n      T: ${{ secrets.T }}\n"
    assert run(text) == []


def test_caller_passing_bootstrap_secret_name_fails():
    text = "on: push\njobs:\n  c:\n    uses: ./r.yml\n    secrets:\n      BOOTSTRAP_SA_KEY: x\n"
    assert run(text)


def test_workflow_call_with_environment_fails():
    on = "on:\n  workflow_call:\n"
    assert run(wf(on, "    environment: dev"))
    assert run(wf(on, "    environment:\n      name: dev"))
    assert run("on: workflow_call\n" + job("    environment: dev"))
    assert run(wf(on)) == []


def test_apply_workflow_may_use_secrets_and_environment():
    text = "on:\n  workflow_dispatch:\n" + job(
        "    environment: bootstrap-dev",
        "      - run: echo\n        env:\n          K: ${{ secrets.BOOTSTRAP_SA_KEY }}",
    )
    assert run(text, APPLY) == []


def test_apply_workflow_rejects_other_triggers():
    for on in (
        "on: push\n",
        "on: [workflow_dispatch, push]\n",
        "on:\n  workflow_dispatch:\n  pull_request:\n",
        "on:\n  workflow_dispatch:\n  workflow_call:\n",
        "on:\n  pull_request_target:\n",
        "on:\n  schedule:\n    - cron: '0 0 * * *'\n",
        "on:\n  workflow_run:\n    workflows: [x]\n",
        "name: no triggers\n",
    ):
        assert run(on + job("    environment: bootstrap-dev"), APPLY), on


def test_apply_workflow_dispatch_forms_pass():
    for on in (
        "on: workflow_dispatch\n",
        "on: [workflow_dispatch]\n",
        "on:\n  workflow_dispatch:\n",
    ):
        assert run(on + job("    environment: bootstrap-dev"), APPLY) == [], on


def test_apply_name_elsewhere_is_not_exempt():
    text = "on: workflow_dispatch\n" + job("    environment: bootstrap-dev")
    assert run(text, "other/bootstrap-apply.yml")


def test_composite_action_secret_and_env_fail():
    action = (
        "runs:\n  using: composite\n  steps:\n    - shell: bash\n      run: echo {x}\n"
    )
    path = ".github/actions/a/action.yml"
    assert cbw.check_text(path, action.format(x="${{ secrets.BOOTSTRAP_SA_KEY }}"))
    assert cbw.check_text(path, action.format(x="bootstrap-dev"))
    assert cbw.check_text(path, action.format(x="ok")) == []


def test_apply_path_composite_named_action_is_not_exempt():
    action = "runs:\n  using: composite\n  steps:\n    - run: echo bootstrap-dev\n      shell: bash\n"
    assert cbw.check_text(APPLY.replace("bootstrap-apply.yml", "action.yml"), action)


def test_on_key_boolean_true_is_handled():
    # PyYAML reads a bare `on` key as boolean True; triggers() must still see it.
    doc = cbw.yaml.load("on:\n  workflow_dispatch:\n", Loader=cbw._Loader)
    assert True in doc and cbw.triggers(doc) == {"workflow_dispatch"}
    assert cbw.triggers({"on": "push"}) == {"push"}


def test_duplicate_keys_and_bad_yaml_fail():
    assert run(
        "on: push\njobs:\n  j:\n    environment: dev\n    environment: bootstrap-dev\n"
    )
    assert run("on: [unclosed")
    assert run("")


def test_discovery_finds_workflows_and_actions(tmp_path):
    (tmp_path / ".github/workflows").mkdir(parents=True)
    (tmp_path / ".github/workflows/a.yml").write_text(wf())
    (tmp_path / ".github/workflows/b.yaml").write_text(wf())
    (tmp_path / ".github/workflows/README.md").write_text("bootstrap-dev")
    (tmp_path / "x/y").mkdir(parents=True)
    (tmp_path / "x/y/action.yaml").write_text(
        "runs:\n  using: composite\n  steps: []\n"
    )
    (tmp_path / ".git/hooks").mkdir(parents=True)
    (tmp_path / ".git/hooks/action.yml").write_text("bad: [")
    assert cbw.discover(tmp_path) == [
        ".github/workflows/a.yml",
        ".github/workflows/b.yaml",
        "x/y/action.yaml",
    ]


def test_discovery_does_not_skip_directories_a_local_uses_can_reach(tmp_path):
    reachable = ("venv", ".venv", "node_modules", ".terraform", "__pycache__")
    for name in reachable:
        (tmp_path / name / "pkg").mkdir(parents=True)
        (tmp_path / name / "pkg/action.yml").write_text(
            "runs:\n  using: composite\n  steps: []\n"
        )
    assert cbw.discover(tmp_path) == sorted(f"{n}/pkg/action.yml" for n in reachable)


def test_composite_action_in_a_skipped_name_directory_is_checked(tmp_path):
    (tmp_path / ".venv/lib").mkdir(parents=True)
    (tmp_path / ".venv/lib/action.yml").write_text(
        "runs:\n  using: composite\n  steps:\n    - run: echo bootstrap-dev\n      shell: bash\n"
    )
    files, problems = cbw.check_repo(tmp_path)
    assert files == [".venv/lib/action.yml"] and problems


WHOLE_CONTEXT = (
    "${{ secrets }}",
    "${{secrets}}",
    "${{ toJSON(secrets) }}",
    "${{ toJSON((secrets)) }}",
    "${{ tojson( ( secrets ) ) }}",
    "${{ format('{0}', secrets) }}",
    "${{ fromJSON(toJSON(secrets)).BOOTSTRAP_SA_KEY }}",
    "${{ secrets || '' }}",
    "${{ inputs.x && secrets }}",
    "${{ SECRETS }}",
)


def test_whole_secrets_context_fails_in_run_with_and_env():
    for expr in WHOLE_CONTEXT:
        assert run(wf(extra=f"      - run: echo '{expr}'")), expr
        assert run(
            wf(extra=f"      - uses: ./x\n        with:\n          s: {expr}")
        ), expr
        assert run(wf(extra=f"      - run: echo\n        env:\n          S: {expr}")), (
            expr
        )


def test_whole_secrets_context_fails_in_a_bare_if_expression():
    assert run(wf(extra="      - run: echo\n        if: toJSON(secrets) != ''"))
    assert run(wf(extra="      - run: echo\n        if: format('{0}', secrets) != ''"))


def test_whole_secrets_context_fails_in_the_apply_workflow_and_in_actions():
    assert run(
        wf(extra="      - run: echo\n        env:\n          S: ${{ secrets }}"), APPLY
    )
    action = "runs:\n  using: composite\n  steps:\n    - run: echo ${{ toJSON(secrets) }}\n      shell: bash\n"
    assert cbw.check_text(".github/actions/x/action.yml", action)


def test_named_secrets_and_lookalikes_do_not_trip_the_whole_context_rule():
    for expr in (
        "${{ secrets.GITHUB_TOKEN }}",
        "${{ secrets['GITHUB_TOKEN'] }}",
        "${{ github.token }}",
        "${{ vars.secrets }}",
        "${{ inputs.secrets }}",
        "${{ format('{0}', 'secrets') }}",
        "${{ 'the secrets are safe' }}",
    ):
        text = wf(extra=f"      - run: echo hi\n        env:\n          S: {expr}")
        assert run(text) == [], expr
    # A key or prose that merely says secrets is not an expression.
    assert run(wf(extra="      - name: Check secrets\n        run: echo secrets")) == []


def test_repo_scan_reports_violation(tmp_path):
    (tmp_path / ".github/workflows").mkdir(parents=True)
    (tmp_path / ".github/workflows/a.yml").write_text(
        wf(env_line="    environment: bootstrap-dev")
    )
    result = subprocess.run(
        [
            sys.executable,
            str(ROOT / "scripts/check_bootstrap_workflows.py"),
            str(tmp_path),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 1
    assert "a.yml" in result.stdout


def test_current_repository_passes():
    files, problems = cbw.check_repo(ROOT)
    assert problems == []
    assert ".github/workflows/verify-deployer-identity.yml" in files
    result = subprocess.run(
        [sys.executable, str(ROOT / "scripts/check_bootstrap_workflows.py")],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0


def test_scan_expressions_respects_string_literals():
    f = cbw.scan_expressions
    assert f("${{ a }}") == ([" a "], True)
    assert f("x ${{ a }} y ${{ b }} z") == ([" a ", " b "], True)
    assert f("${{ format('}}{0}', secrets) }}") == (
        [" format('}}{0}', secrets) "],
        True,
    )
    assert f("${{ 'it''s }} here' }}") == ([" 'it''s }} here' "], True)
    assert f("no expression") == ([], True)
    assert f("${{ secrets")[1] is False
    assert f("${{ 'open }}")[1] is False


def test_braces_inside_literals_do_not_hide_whole_secrets_context():
    for expr in (
        "${{ format('}}{0}', secrets) }}",
        "${{ format('}} }}', toJSON(secrets)) }}",
        "${{ format('it''s }}', secrets) }}",
        "${{ '}}' && secrets }}",
        "${{ 'a' }} ${{ format('}}{0}', secrets) }}",
        "${{ 'x' }}${{ secrets }}",
        "${{ format('}}', secrets) }} and ${{ 'y' }}",
    ):
        assert any(
            "secrets" in p
            for p in run(
                wf(
                    extra=f"      - run: echo hi\n        env:\n          S: |\n            {expr}"
                )
            )
        ), expr


def test_braces_inside_literals_do_not_hide_dynamic_secrets_access():
    body = "${{ format('}}', secrets[format('{0}', inputs.x)]) }}"
    assert any(
        "secrets" in p
        for p in run(
            wf(
                extra=f"      - run: echo hi\n        env:\n          S: |\n            {body}"
            )
        )
    )


def test_unterminated_expression_fails_closed():
    for value in (
        "${{ secrets.GITHUB_TOKEN",
        "${{ 'open }}",
        "x ${{ format('}}', 'a') ",
    ):
        text = wf(
            extra=f"      - run: echo hi\n        env:\n          S: |\n            {value}"
        )
        assert any("unterminated" in p for p in run(text)), value
        assert any("unterminated" in p for p in run(text, APPLY)), value


def test_bare_if_with_braces_in_literal_is_scanned():
    text = wf(extra="      - run: echo\n        if: format('}}{0}', secrets) != ''")
    assert any("whole-context" in p for p in run(text))
    text = wf(
        extra="      - run: echo\n        if: ${{ format('}}{0}', secrets) != '' }}"
    )
    assert any("whole-context" in p for p in run(text))


def test_no_false_positives_on_named_secrets_and_literals():
    for value in (
        "${{ secrets.BOOTSTRAP_SA_KEY }}",
        "${{ secrets['BOOTSTRAP_SA_KEY'] }}",
        "${{ format('}}{0}', 'secrets') }}",
        "${{ format('it''s secrets }}', github.sha) }}",
        "${{ 'secrets' }} ${{ secrets.GITHUB_TOKEN }}",
    ):
        text = wf(
            extra=f"      - run: echo hi\n        env:\n          S: |\n            {value}"
        )
        assert run(text, APPLY) == [
            p for p in run(text, APPLY) if "only workflow_dispatch" in p
        ], value
        assert not [
            p for p in run(text, APPLY) if "secrets" in p and "BOOTSTRAP" not in p
        ], value


def test_apply_workflow_named_secrets_are_not_flagged():
    text = (ROOT / APPLY).read_text(encoding="utf-8")
    assert cbw.check_text(APPLY, text) == []


# Run-identity assertion in the preflight job (design section 12.6 and 12.11 Q5)
def _real_apply():
    return (ROOT / APPLY).read_text(encoding="utf-8")


def test_real_apply_preflight_has_the_run_identity_step():
    assert cbw.check_apply_preflight(APPLY, _real_apply()) == []


def test_apply_preflight_identity_removal_is_rejected():
    text = _real_apply()
    for old, new, needle in (
        (" --require-run-identity", "", "--require-run-identity"),
        (
            "          GITHUB_WORKFLOW_SHA: ${{ github.workflow_sha }}\n",
            "",
            "GITHUB_WORKFLOW_SHA",
        ),
        ("          GITHUB_SHA: ${{ github.sha }}\n", "", "GITHUB_SHA"),
        (
            "EXPECTED_COMMIT: ${{ inputs.expected_commit }}",
            "EXPECTED_COMMIT: x",
            "EXPECTED_COMMIT",
        ),
    ):
        assert old in text, old
        problems = cbw.check_apply_preflight(APPLY, text.replace(old, new, 1))
        assert any(needle in p for p in problems), (old, problems)


def test_apply_preflight_expression_in_run_is_rejected():
    text = _real_apply().replace(
        '--expected-commit "$EXPECTED_COMMIT"',
        "--expected-commit ${{ inputs.expected_commit }}",
        1,
    )
    assert any("in run" in p for p in cbw.check_apply_preflight(APPLY, text))


def test_apply_without_a_preflight_script_step_is_rejected():
    text = _real_apply().replace("preflight.py", "other.py")
    assert cbw.check_apply_preflight(APPLY, text)
