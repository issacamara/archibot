# Design: apply infra/bootstrap from GitHub Actions

## Identity and status

- Decision record: [ADR-012](adr/ADR-012-bootstrap-apply-from-github-actions.md). Issue #126, PR #127. Amends ADR-005 (bootstrap apply path only).
- Revision 2, addressing QA findings F1 to F11 on head `87357bafe9791618df163fcf428c628712913e28`. Base: `origin/development` at `b74064f6f6af5d96f40412c7290f361eb170a143`. Inputs: README "Bootstrap infrastructure", `infra/bootstrap`, `verify-deployer-identity.yml`, ADR-005, ADR-011.
- Visual: [sequence-bootstrap-apply.puml](sequence-bootstrap-apply.puml). Archify is not installed: no `.archify.*` outputs. Known gap, does not block approval.
- Skills used: `factory-threat-modeling` (project `.claude/skills`, factory revision `a0b00b49b3438a60741c8563c424a0982c2e6a67` per `.factory.json`) for section 8. No Terraform or CI skill exists in the catalog.
- Design only. No credential, apply, IAM change, ruleset, workflow or Terraform code is part of this phase.

## 1. Scope

In: a one-time, manually dispatched workflow that plans and applies `infra/bootstrap` for the **dev** environment, which already has bootstrap state, in two stages (`identity-add`, `identity-prune`), moving the Workload Identity provider condition and members from the slug to the numeric repository and owner IDs (README migration, ADR-011). The same plan also applies the bootstrap changes already in `infra/bootstrap` (deployer `roles/cloudtasks.queueAdmin`, planner custom role `cloudtasks.queues.getIamPolicy`) and the changes this design adds (state bucket lifecycle rules, prefix-scoped state access, section 2.1).

Out: prod (see decision D1; a later ADR amendment adds a prod stage), first bootstrap of a project with no state, changes to `infra/app`, budget values, and implementation code.

Acknowledged deviation (owner to confirm at the gate): the runner service account, its key, the GitHub environment and the secrets are created outside Terraform. A plan must not manage the credential that is applying it.

## 2. Resources

### 2.1 Terraform (implementation issues, listed as the contract)

| Resource or file | Change |
| --- | --- |
| `infra/bootstrap/backend.tf` | `terraform { backend "gcs" {} }` (partial). The workflow passes `-backend-config="bucket=<project>-tfstate" -backend-config="prefix=bootstrap"`. Local use afterwards uses the same flags. |
| `infra/bootstrap/env/dev.workflow.tfvars` (committed, non-secret) | The single source of non-secret values for the workflow: `project_id`, `environment = "dev"`, `region`, `budget_amount`, `budget_currency`. The owner's local tfvars are the reference; the implementation copies the real values after the owner confirms them on the issue. Repository and owner IDs come from `github.repository_id` and `github.repository_owner_id`; `retain_legacy_github_bindings` comes from the stage; `billing_account_id` comes from the secret as `TF_VAR_billing_account_id`; `github_repository` keeps its default. A mismatch with live values (for example budget or region) shows as an unexpected update and fails the guard; it is then fixed in the committed file by a reviewed PR. |
| `google_storage_bucket.state` | Add `lifecycle { prevent_destroy = true }` and one lifecycle rule for prefix `bootstrap-plans/` (delete live objects at age 1 day, and delete noncurrent versions at `days_since_noncurrent_time = 1`, so a deleted or expired plan does not survive 30 days on a versioned bucket). The existing 30 day noncurrent rule stays for every other prefix. This is an in-place update listed in the `identity-add` expected set. |
| `google_storage_bucket_iam_member.state_deployer` and `state_planner` | Replace the bucket-wide grants with the same roles plus an IAM condition limiting objects to prefix `app/` (`resource.name.startsWith("projects/_/buckets/<project>-tfstate/objects/app/")`). Neither the planner (any same-repository PR plan job) nor the deployer can then read `bootstrap/` state or `bootstrap-plans/` objects, including noncurrent versions. This is part of the cutover work, merged before the first dispatch, not an optional hardening. Verified by `plan-dev` and Deploy dev still working (section 6); if listing needs a bucket-level permission, the implementation adds the narrowest object-list grant and records it. |
| `infra/bootstrap/.terraform.lock.hcl` | Committed. |
| `infra/bootstrap/guard/` | Per-stage guard specification, guard script, preflight static checks and tests (section 4.4). |
| `.github/CODEOWNERS` | Entries for `.github/workflows/**`, `infra/**`, `scripts/**`, `docs/architecture/adr/**` naming `issacamara`. |

No Terraform resource manages `bootstrap-runner`, its key or its roles.

### 2.2 GCP, owner created (dev only)

| Item | Definition |
| --- | --- |
| Service account | `bootstrap-runner@dev-archibot.iam.gserviceaccount.com`, display name "Bootstrap apply (temporary)", **disabled** until just before a dispatch and disabled again after each stage. |
| Project roles | `roles/serviceusage.serviceUsageAdmin`, `roles/storage.admin`, `roles/iam.workloadIdentityPoolAdmin`, `roles/iam.serviceAccountAdmin`, `roles/iam.roleAdmin`, `roles/resourcemanager.projectIamAdmin`. Each grant carries the IAM condition `request.time < timestamp("<creation time + 24 hours>")`. |
| Billing account role | `roles/billing.costsManager` on the billing account (for `google_billing_budget` only). Billing account bindings may not support conditions; the disabled service account and removal at decommission are the controls. |
| Not granted | `roles/owner`, `roles/editor`, any Run, Firestore, Secret Manager, Artifact Registry or Cloud Tasks role, organization or folder roles, token creator or key admin on other accounts. |

`projectIamAdmin` lets the credential grant any role, so it is effectively a project administrator. The condition and the disabled state limit forgotten or leaked keys; they do not stop a malicious workflow during an enabled window (the runner could edit its own conditions). Against that, the guard forbids any change to the runner's own bindings, and section 4 controls what can run. The role set is confirmed by the first real plan; a missing permission fails the plan and the owner adds only the named role, recorded on the issue.

### 2.3 GitHub (owner created; the owner may use `gh api` with their own login)

| Item | Definition |
| --- | --- |
| Environment | `bootstrap-dev` only. Required reviewer `issacamara`. Prevent self-review off (accepted risk, decision D2). Deployment branches: custom policy, only `development`. Administrators may not bypass. |
| Environment secrets | `BOOTSTRAP_SA_KEY`, `BOOTSTRAP_BILLING_ACCOUNT_ID`. Environment-level only. |
| Environment variables | `BOOTSTRAP_PROJECT_ID`. |
| Ruleset on `development` | Precondition (section 2.4). |
| Repository settings | Actions default workflow permission read-only. |

Environment secrets are not bound to a workflow file: any workflow merged to `development` that names `bootstrap-dev` can request them, and only the approval prompt, the ruleset, CODEOWNERS and the disabled service account stop it. Section 4.2 adds the pre-approval job and 4.1 the static check for other workflows.

Agents never create, read or handle these secrets, the key or the billing account value.

### 2.4 Preconditions the owner completes before creating the key

Owner actions; the agents do not create them.

1. Branch ruleset on `development`: require a pull request, block force pushes and deletion, require the repository's required status checks, no bypass actors. Required approvals stay 0 because the sole author cannot approve their own PR; CODEOWNERS is therefore advisory and visible, and the merge decision is the owner's `check_gate.py` decision on the exact head (AGENTS.md).
2. The implementation PRs (Terraform, guard, workflow, CODEOWNERS) are merged and their merge commit recorded on issue #126.
3. Environment `bootstrap-dev`, its secrets and variable created as in 2.3; the service account created disabled and its conditioned grants made.
4. Local state uploaded (section 5) and the owner's reference tfvars compared with `dev.workflow.tfvars`.
5. Only then: enable the service account and create the key (section 3).

## 3. Credential

| Aspect | Decision |
| --- | --- |
| Type | Service account JSON key of the dedicated `bootstrap-runner`. A key is chosen over an impersonated 1 hour token because it survives the two approvals. |
| Who creates | The owner, immediately before each dispatch and after the section 2.4 preconditions. One key per stage. |
| Where it lives | Environment secret `BOOTSTRAP_SA_KEY` of `bootstrap-dev` only. Never in the repository, a PR, chat, an issue or an artifact. Visible to no agent. |
| Lifetime (enforced, decision D3) | Grants expire by IAM condition 24 hours after creation, and the service account is disabled outside a dispatch window. After each stage: disable the SA and delete the key and the environment secret. A stage retried later gets a new key and new conditions. |
| Rotation | None; a retry uses a new key and the previous one is deleted first. |
| Deletion | After the last stage and its verification: (1) delete keys and verify with `gcloud iam service-accounts keys list` that only system-managed keys remain, (2) delete the environment secrets, (3) remove the billing role, (4) delete the service account, (5) delete the environment, (6) merge a PR that removes `bootstrap-apply.yml` (decision D4), (7) record times on issue #126. |
| Leak response | (1) Disable the service account, (2) delete the key, (3) delete the environment secret, (4) cancel running runs, (5) read Cloud Audit Logs admin activity for the principal and compare project IAM, the provider and bucket IAM with the last reviewed plan, (6) revert unexpected changes through a reviewed plan or the owner console, (7) record on issue #126; create a new key only after the cause is understood. |

## 4. Workflow design (contract for implementation)

### 4.1 Trigger, gating and static checks

- `on: workflow_dispatch` only, input `stage` (choice `identity-add`, `identity-prune`). No `environment` input (dev only). No `pull_request`, `pull_request_target`, `push`, `schedule` or `workflow_run`.
- Top-level `permissions: {}`; jobs add only `contents: read`. No `id-token`.
- Each job fails unless `github.ref == 'refs/heads/development'` and `github.triggering_actor == 'issacamara'` (not only `github.actor`, which stays the original actor on a re-run); the environment deployment branch rule enforces the ref a second time.
- `concurrency: group bootstrap-dev`, `cancel-in-progress: false`.
- Actions pinned to full SHAs with version comments (`checkout` with `persist-credentials: false`, `google-github-actions/auth`, `hashicorp/setup-terraform` with a pinned Terraform version and `terraform_wrapper: false`). `timeout-minutes` on every job. Terraform runs with `-input=false -no-color`.
- Inputs reach `run` steps only through `env:`. The billing account ID reaches Terraform as `TF_VAR_billing_account_id` through `env:` (never `-var=`, never interpolated in `run`).
- Terraform output never reaches the public log: `plan`, `show` and `apply` stdout and stderr are redirected to files in a runner directory removed in an `always()` step. The public summary is generated by the guard script from the JSON plan (addresses, actions, allowed attribute names), not from Terraform text.
- A repository check (in the implementation PR, extending `repository-checks`) fails any workflow other than `bootstrap-apply.yml` that references `bootstrap-dev` or `BOOTSTRAP_*`, and fails if `bootstrap-apply.yml` has any other trigger.

### 4.2 Jobs

**Job 1, `preflight`** (no environment, no secrets, `contents: read`). Checks out the commit, prints and records in the job summary: commit SHA, SHA-256 of `bootstrap-apply.yml`, of the tree `infra/bootstrap/` (including `.terraform.lock.hcl`, `env/dev.workflow.tfvars` and `guard/`), and of the guard script. Runs the plan-time static checks: fail if `infra/bootstrap` contains `data "external"`, any `provisioner`, `local-exec`, `external` or `null` providers, a provider source not in the lock file, or a module source other than local. Output: the hashes. The owner approves approval 1 only if these equal the hashes of the approved implementation PR merge commit (recorded on issue #126). Because this job needs no environment, the owner can read it before the secret is released.

**Job 2, `plan`** (`needs: preflight`, `environment: bootstrap-dev`, approval 1).
1. Actor and ref checks. Authenticate with `google-github-actions/auth` (`credentials_json`, `cleanup_credentials` enabled); the implementation verifies where the key file is written (not assumed to be the runner temp directory) and deletes it in the `always()` step.
2. Fail unless `gs://dev-archibot-tfstate/bootstrap/default.tfstate` exists. `terraform init` with the backend flags and `-lockfile=readonly`.
3. `terraform plan -out=plan.tfplan -lock-timeout=60s -var-file=env/dev.workflow.tfvars -var retain_legacy_github_bindings=<stage>` with output redirected; `terraform show -json plan.tfplan` into the guard.
4. Guard (4.4). On failure store nothing.
5. Upload `plan.tfplan` and a metadata object (`commit`, hashes from `preflight`, stage, plan SHA-256) to `bootstrap-plans/<run_id>-<run_attempt>.*` in the state bucket. No GitHub artifact. Print the plan SHA-256 as a job output and in the summary together with the guard-generated table: resource address and action, IAM members and roles added or removed, provider condition and mappings before and after. The metadata is an audit record; the control is the plan hash plus Terraform's stale plan check (the commit is the same for every job of a run, so it is not claimed as a binding).

**Job 3, `apply`** (`needs: plan`, same environment, approval 2).
1. Actor and ref checks, auth, init, lock file.
2. Fetch the plan; fail unless its SHA-256 equals `needs.plan.outputs.plan_sha256` (a job output, not read from the bucket).
3. Re-run the guard on `terraform show -json` of the saved plan.
4. `terraform apply -input=false plan.tfplan`, no `-auto-approve`, no re-plan; output redirected. Terraform rejects the plan if state changed since planning.
5. Delete the plan objects (live and noncurrent versions; with the prefix rule above they also expire in 1 day), then `terraform plan -detailed-exitcode` and require exit 0.
6. On failure keep the plan for diagnosis until the rule removes it. Document: a plan older than 1 day is gone, so approval 2 after more than a day fails closed and the plan job is re-run.

### 4.3 Environment and prod

`bootstrap-dev` only. Adding prod means an ADR amendment with its own environment, state, runner SA and guard spec.

### 4.4 Stage guard (deny by default)

A guard specification per stage is committed in `infra/bootstrap/guard/stage-<stage>.json` and reviewed in the implementation PR. The guard reads the JSON plan and fails unless every `resource_changes` entry matches an entry in the stage specification by address, resource type, action set and the **changed attribute paths** (before/after diff). Anything not listed fails, including `no-op`-free surprises such as new resource types (`google_service_account_key`, `*_iam_binding`, `*_iam_policy`, extra service accounts or pools), `data` sources with side effects and provider changes. Also global rules in both stages:

- Never created, deleted or replaced: state bucket, pool, provider (delete or replace only), both service accounts, budget, `google_project_service.apis`.
- No resource may reference the member or email of `bootstrap-runner`, or any member outside: the deployer and planner service accounts and the two principal sets built from this run's repository ID.
- Roles on every IAM resource must be in `guard/allowed-roles.txt` (the deployer roles, `roles/viewer`, `roles/iam.workloadIdentityUser`, `roles/storage.objectAdmin`, `roles/storage.objectViewer`, the planner custom role). Conditions allowed only on the two state bucket grants and must equal the committed prefix expression.
- `google_project_iam_custom_role.planner_extra`: the permission list must equal the committed list exactly (the five read permissions in `main.tf`); any added or removed permission fails.
- The provider `attribute_condition` must equal exactly `assertion.repository_id == "<github.repository_id>" && assertion.repository_owner_id == "<github.repository_owner_id>"` built from the run contexts, and `attribute_mapping` must equal the stage's exact map (below). The OIDC issuer URI must be unchanged.
- Budget attributes, region and bucket location: no change.

Stage `identity-add` (`retain_legacy_github_bindings = true`) expected set: provider update (condition and the two ID mappings; the two legacy mappings retained); create of `deployer_wif_by_id` and `planner_wif_by_id`; `moved` renames of the legacy members; create of missing `google_project_iam_member.deployer[...]` (including `roles/cloudtasks.queueAdmin`); update of `planner_extra`; update of the state bucket (lifecycle rules and `prevent_destroy` have no API effect, lifecycle rule only); replace of the two bucket IAM members with the conditioned members (create the conditioned and delete the unconditioned bucket members, the only deletes allowed in this stage). No other delete.

Stage `identity-prune` (`false`): the only deletes are `deployer_wif[0]` and `planner_wif[0]`; the only provider update is removal of the two legacy attribute mappings (`attribute.repository`, `attribute.repository_ref`); nothing else changes.

The preflight job also runs the guard's own unit tests so a guard change is visible in the same hash.

## 5. State and locking

- Backend: GCS bucket `dev-archibot-tfstate`, prefix `bootstrap` (separate from `app`), versioned, private, uniform access, public access prevention enforced, native lock object `bootstrap/default.tflock`. Workflow concurrency group prevents parallel runs.
- Today the bootstrap state is a local file on the owner's machine (README). Chicken-and-egg: the bucket is created by the configuration that stores its state in it. For dev the bucket exists; the owner uploads the local `terraform.tfstate` once, as an object, to `gs://dev-archibot-tfstate/bootstrap/default.tfstate` (`gcloud storage cp` or console; not a Terraform command), keeping the local file as a backup. The workflow fails closed if the object is absent; the guard fails if a plan wants to create the bucket, pool, provider or service accounts (an empty or wrong state). If the local state is lost, recovery by `import` blocks is a separate reviewed decision.
- Access after cutover: runner (storage.admin, temporary), owner, deployer (objectAdmin, prefix `app/` only), planner (objectViewer, prefix `app/` only). Bootstrap state contains no secret values but includes the billing account ID.
- Destroy guard: `prevent_destroy` and the guard's protected addresses.
- State recovery: restoring an older object generation without reverting live IAM creates drift; it is a last resort, owner action, always followed by a fresh plan and review.
- Lock release: if a run died holding the lock, confirm no run is active, then delete `gs://dev-archibot-tfstate/bootstrap/default.tflock` and record it on issue #126.

## 6. Verification

Run after each stage, and a baseline before. Evidence goes on issue #126.

| Check | Pass condition |
| --- | --- |
| Pre-approval hashes | `preflight` hashes equal the approved implementation merge commit's. |
| Plan review | Guard table matches the stage's expected set; plan SHA-256 equals the one checked in apply. |
| Post-apply drift | `terraform plan -detailed-exitcode` exits 0 in the apply job. |
| Provider state | Live provider shows the exact ID-based condition; after `identity-prune`, no slug mappings (`gcloud iam workload-identity-pools providers describe`, non-secret fields). |
| Verify deployer identity | Dispatch with `dev` on `development` after each stage; require an executed, successful auth job. |
| Deploy dev auth | A `Deploy dev` run reaches a green `google-github-actions/auth` step. |
| Planner path and narrowed state access | A same-repository PR touching `infra/**` gets a successful `plan-dev`; Deploy dev still reads and writes `app/` state; the planner cannot read `bootstrap/` objects (negative check). |
| queueAdmin sufficiency | The deployer holds `roles/cloudtasks.queueAdmin` after `identity-add`; a real dev `Deploy dev` plan and apply of `infra/app` creates and reads the Cloud Tasks queue and IAM without permission errors, with exit 0 drift. A missing permission is named and handled as a change request. |
| Negative checks | Tokens from another repository, owner or the wrong branch are rejected (ADR-011 step 3). |
| Plan removal | After apply, no live or noncurrent plan object remains. |
| Decommission | Keys listed as gone, secrets, billing role, service account, environment deleted; workflow removal PR merged; times recorded. |

## 7. Failure handling and rollback

| Situation | Handling |
| --- | --- |
| Guard rejects the plan | Nothing stored or applied. Fix through a PR (new preflight hashes); re-dispatch. |
| Plan differs from what was reviewed | Apply fails before any change (hash mismatch, Terraform stale plan). The owner re-runs the plan job and reviews again. Never an automatic re-plan. |
| Apply fails or is cancelled midway | Terraform has written completed resources to state. Do not retry the apply job. Release the lock only if no run is active, dispatch a new plan job for the same stage, review the remaining delta, apply. |
| IAM propagation delay | Wait and re-verify; do not prune until `identity-add` is verified. |
| Authentication worse after a stage | Pause. After the repository rename, the slug-based members and mappings can never match a token of `issacamara/archibot`. Re-running `identity-add` after a prune therefore restores no working access; `identity-prune` removes only non-functional grants, and `identity-add` has no real rollback beyond a forward fix of the ID-based condition and members by a reviewed PR and a new dispatch. The before values in the plan summary and state object versions are diagnostic evidence. |
| State corrupted or wrong | Restore a previous generation only as a last resort (section 5), then plan afresh and reconcile live IAM. |
| Key lost, leaked or expired | Leak response (section 3); new key, replace the secret, re-dispatch. |

## 8. Threat model

Scope: the dispatch to apply path for a workflow that holds a project-administering credential. Assets: project IAM and Workload Identity trust, state, the key, billing account ID, deploy availability. Boundaries: owner, GitHub (repository, Actions, environment), GCP project, public readers of a public repository. Unknown: whether the ruleset and environment settings are in place; they are preconditions (2.4) verified before the key exists.

Qualitative impact and likelihood for a single-owner project.

| ID | Scenario | Imp. | Lik. | Mitigations and verification | Residual |
| --- | --- | --- | --- | --- | --- |
| BT1 | Key exposure through a step, log, file or artifact | High | Low | Environment secret, only `auth` reads it, no artifacts, Terraform output redirected, key file removed, `cleanup_credentials`, verify file location and a log grep on the first run; leak response | Short window at GitHub |
| BT2 | Malicious or accidental edit on `development` (workflow, Terraform, guard) uses the secret, including Terraform plan-time code | High | Low | Ruleset and merge decision on exact head, CODEOWNERS, SA disabled outside a window, pre-approval `preflight` hashes and static checks compared to the approved merge commit before the secret is released, repository check that no other workflow uses the environment | Owner is the sole approver and reviewer (D2) |
| BT3 | Approval bypass or self-approval | High | Low | Required reviewer, no admin bypass, branch rule, `triggering_actor` check, ruleset precondition. Self-review is allowed by design; the two prompts and the hash comparison are the control | Accepted risk D2 |
| BT4 | Plan swap between review and apply | High | Low | SHA-256 from a job output, Terraform stale plan, plans unreadable to planner and deployer | None material |
| BT5 | Billing ID or plan data leaked in a public repo or by the planner or deployer | Medium | Medium | Plan not an artifact, no Terraform text in logs, `TF_VAR` via env, prefix-scoped state access, plan expiry including noncurrent versions | Project IDs and SA emails are public already |
| BT6 | Apply grants a dangerous role or widens federation (custom role permission, condition edit, new key or binding) | High | Low | Deny-by-default guard on types, addresses, attributes, exact condition and permission list, role and member allowlists, runner bindings untouchable | Allowlist maintenance |
| BT7 | Action, provider or Terraform binary compromise | High | Low | Pinned SHAs, committed lock file, pinned Terraform, only `auth` and `setup-terraform` run in the job | Upstream compromise at pin time |
| BT8 | Script injection through inputs or commit text | High | Low | Choice input, `env:` indirection, actionlint | None material |
| BT9 | Fork or outside collaborator reads secrets | High | Low | `workflow_dispatch` only, environment secrets, branch policy, no `pull_request_target` | None |
| BT10 | Concurrent runs or stale lock corrupt state | Medium | Low | Concurrency group, GCS lock, versioned state, saved plan | Manual lock release |
| BT11 | Key or workflow left after the cutover | High | Medium | Conditioned grants expire in 24 hours, disabled SA, decommission checklist with key listing, workflow removal PR | Depends on the owner |
| BT12 | State bucket removed or emptied | High | Low | `prevent_destroy`, protected addresses, versioning, local backup | None material |

## 9. Test strategy and acceptance

| Criterion | Evidence |
| --- | --- |
| AC-1 ADR, design, visual, Terraform and GitHub resources | This PR: ADR-012, this document, the `.puml`. Archify visual gap recorded. |
| AC-2 Owner approval | Decision comment by `issacamara` naming the full head SHA; `check_gate.py` confirms. |
| Implementation (later issues) | Guard unit tests with fixture plan JSON (expected plans per stage; forbidden delete; forbidden role; custom role permission added; condition weakened; new key resource; bucket update outside expected; empty state); `terraform fmt`, `validate`, `tflint`, `trivy config`, `terraform test`; actionlint; a test that the workflow has only `workflow_dispatch`, top-level `permissions: {}`, SHA-pinned actions, no `${{ }}` in `run`, `triggering_actor` checks and no other workflow references `bootstrap-dev`. The first real plan is the integration test and is approved by the owner. |

## 10. Working defaults and open questions for the owner

The coordinator applied these defaults pending the owner's answer. Each is an owner decision to confirm at the gate.

- D1: prod is out of scope; no prod input or environment. Prod stays a later ADR amendment. (Previously open question 1; the first bootstrap of a project without state remains undecided.)
- D2: "prevent self-review" off on `bootstrap-dev`. Accepted risk: the sole reviewer approves their own dispatch. Mitigated by the pre-approval hash job, the `development` ruleset and CODEOWNERS.
- D3: key lifetime enforced by IAM condition expiry on the runner's grants and a service account disabled between stages, not by process alone.
- D4: the workflow is removed after the cutover.

Still open:
1. Confirm the deviation that the runner service account, key, environment and secrets are managed outside Terraform.
2. Confirm the dev local bootstrap state file still exists; if lost, recovery needs a separate decision.
3. When prod bootstrap is needed: pre-created bucket plus `import` stage, or manual owner step.

## 11. Suggested implementation breakdown (for Orchestration)

1. Terraform: `backend.tf`, `prevent_destroy`, plan prefix lifecycle rule, conditioned bucket grants, lock file, `dev.workflow.tfvars`, README local-use update (including the planner custom role permission count).
2. Guard: stage specs, allowlists, script, preflight static checks and tests.
3. Workflow `bootstrap-apply.yml`, `.github/CODEOWNERS`, repository check for other workflows using the environment, workflow tests.
4. Owner runbook: ruleset, environment, runner SA and conditioned grants, state upload, dispatch, verify, decommission, workflow removal PR.

The cutover itself (key creation and dispatches) is an owner-approved operation after those issues merge and the section 2.4 preconditions are met.
