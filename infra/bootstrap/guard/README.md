# Bootstrap stage guard

Deny-by-default guard for the bootstrap apply workflow (ADR-012, `docs/architecture/bootstrap-apply-design.md` section 4.4, threats BT6 and BT12). It reads `terraform show -json` output and passes only the exact planned changes of one stage.

```
python infra/bootstrap/guard/guard.py --stage identity-add|identity-prune \
  --plan plan.json --repository-id <id> --owner-id <id>
```

Exit 0 and a markdown summary on stdout when the plan passes; exit 1 and the violations on stdout otherwise; exit 2 for a usage error. Standard library only, no network, no Terraform, deterministic.

| File | Content |
| --- | --- |
| `guard.py` | The guard and the summary renderer. |
| `baseline.json` | Expectations shared by both stages, kept equal to `infra/bootstrap/main.tf` by `tests/test_bootstrap_guard.py`: resource addresses and types, protected addresses, per resource role, member and scope, planner permissions, bucket lifecycle rules, planned configuration. |
| `stage-identity-add.json`, `stage-identity-prune.json` | Per stage: provider `attribute_mapping`, the `retain_legacy_github_bindings` value and the entries that may change (address, type, action sets, changed attribute paths, `previous_address` of `moved` renames). Every other entry must be a no-op. |
| `allowed-roles.txt`, `allowed-members.txt` | Role and member allowlists. The `bootstrap-runner` is deliberately absent. |

A change in a spec file is a reviewed security change: it needs a new merge and a new recorded commit (design section 2.4). Fixtures in `tests/bootstrap_guard_plans.py` are hand built from the provider schemas; the first real plan (issue #138) is the integration evidence.
