# Bootstrap stage guard

Deny-by-default guard for the bootstrap apply workflow (ADR-012 (bootstrap), `docs/architecture/bootstrap-apply-design.md` section 4.4, threats BT6 and BT12). It reads `terraform show -json` output and passes only the exact planned changes of one stage.

```
python infra/bootstrap/guard/guard.py --stage identity-add|identity-prune \
  --plan plan.json --repository-id <id> --owner-id <id>
```

Exit 0 and a markdown summary on stdout when the plan passes; exit 1 and the violations on stdout otherwise; exit 2 for a usage error. Standard library only, no network, no Terraform, deterministic.

| File | Content |
| --- | --- |
| `guard.py` | The guard and the summary renderer. |
| `baseline.json` | Expectations shared by both stages, bound to `infra/bootstrap/main.tf` by `tests/test_bootstrap_guard.py` (addresses and types, deployer roles, APIs, planner permissions, lifecycle rule values, mapping values, the state and viewer roles, the by-ID and legacy member attributes, `prevent_destroy`, the legacy repository default, `deploy_branch`, variable and output names, the provider condition template, `~> 6.0`; anything not listed here is not bound and is enforced only at plan time): resource addresses and types, protected addresses, per resource role, member and scope, planner permissions, bucket lifecycle rules, planned configuration. |
| `stage-identity-add.json`, `stage-identity-prune.json` | Per stage: provider `attribute_mapping`, the `retain_legacy_github_bindings` value and the entries that may change (address, type, action sets, changed attribute paths, `previous_address` of `moved` renames). Every other entry must be a no-op. |
| `preflight.py` | The `preflight` job's script (design 4.2 job 1, threat BT2); see below. |
| `allowed-roles.txt`, `allowed-members.txt` | Role and member allowlists. The `bootstrap-runner` is deliberately absent. |

A change in a spec file is a reviewed security change: it needs a new merge and a new recorded commit (design section 2.4). Fixtures in `tests/bootstrap_guard_plans.py` are hand built from the provider schemas; the first real plan (issue #138) is the integration evidence.

## Contract for the apply workflow

- Key only on the guard exit code (0 passes). `planned_values`, `checks`, `applyable`, `complete` and the values of `prior_state` (beyond the protected addresses) are not judged; they do not drive what `terraform apply` of the saved plan does. The summary says it is not an approval and never contains an approval keyword; approvals stay with the owner's environment gates.
- `retain_legacy_github_bindings` passed with `-var` is recorded by Terraform as the string `"true"` or `"false"`. The guard accepts exactly those two strings or the matching boolean for the stage, nothing else (no `True`, no padding, no `1`).
- The project number inside IAM members must equal the one in the pool name of the plan.
- Provider 7.x puts `before_identity` and `after_identity` in every change. `versions.tf` pins `~> 6.0`, which does not emit them, so the guard fails closed on them (tested). Moving the provider constraint needs a reviewed spec change in the same PR.
- Real-plan shape (variables, configuration, change keys) is covered by the sanitized `tests/fixtures/bootstrap_guard/real_plan_shape.json`, captured from Terraform 1.13.5 with google 6.50.0. Updates, moves and unknown values on live state are still hand-built fixtures; the first plan of #138 covers them.

## Preflight

```
python infra/bootstrap/guard/preflight.py --expected-commit $(git rev-parse HEAD)
```

Runs before any secret exists; exit 0 passes, 1 fails, 2 is a usage error. Standard library only. It checks, in order, and stops at the first failing step:

0. With `--require-run-identity` (the workflow passes it) first: `GITHUB_WORKFLOW_SHA`, `GITHUB_SHA` and `--expected-commit` must each be exactly 40 lowercase hex characters and identical, else `FAIL [run-identity]` and exit 1 (malformed values are not echoed). The workflow passes the three values through `env:`. This is where the rule lives (`check_run_identity`); design 12.6.
1. `--expected-commit` is exactly 40 lowercase hex characters (checked before any subprocess; no short refs, branch names or options) and equals `git rev-parse HEAD`.
2. Prints the audit values: the tree ID of `infra/bootstrap` and the blob ID of `.github/workflows/bootstrap-apply.yml`. They are labelled as **not a control** and never compared. While the workflow file does not exist yet (it arrives in #135) the blob is printed as `ABSENT` and the run still passes; `--require-workflow` (for the workflow's own call) fails when it is absent.
3. Static scan of `infra/bootstrap` (comments, strings with escapes and interpolation, and heredocs are tokenized, not text-searched; anything that does not parse fails): `data` sources other than `google_project`, any `provisioner`, `local-exec` or `remote-exec`, `backend` or `cloud` blocks, module calls, a provider set different from `hashicorp/google` (`required_providers`, `provider` blocks, resource and data type prefixes, provider-defined functions, the lock file), `terraform.tfvars*`, `*.auto.tfvars*`, `*override.tf` and `override.tf.json`, `.terraformrc` and `terraform.rc`, `.terraform` content, any symbolic link, and `*.tf.json` files that contain any of the above or any top-level block outside `terraform`, `provider`, `variable`, `output`, `locals`, `resource`, `data` and `moved`. Unparseable, non UTF-8 or oversized files fail. The same construct rules also apply to `*.tftest.hcl` files.
4. Runs `tests/test_bootstrap_guard.py` with the current interpreter in a subprocess (fixed arguments, no shell, 600 second limit, bytecode writing off), only when the earlier steps passed. `--skip-guard-tests` exists for fixture trees in `tests/test_bootstrap_preflight.py` only and is shown in the result.

Limit, stated plainly: the script and its call live in files a malicious or mistaken merge could edit. It stops accidental drift. The control is the owner comparing the commit SHA on each approval prompt with the SHA recorded on issue #126. Tests: `python -m pytest tests/test_bootstrap_preflight.py`.
