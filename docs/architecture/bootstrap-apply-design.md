# Design: apply infra/bootstrap from GitHub Actions

## Identity and status

- Decision record: [ADR-012](adr/ADR-012-bootstrap-apply-from-github-actions.md). Issue #126, PR #127. Amends ADR-005 (bootstrap apply path only).
- Revision 4, addressing QA findings F1 to F11 (revision 2), N1 to N9 (revision 3) and M1 to M6 (revision 4). Base: `origin/development` at `b74064f6f6af5d96f40412c7290f361eb170a143`. The current head SHA is in the PR. Inputs: README "Bootstrap infrastructure", `infra/bootstrap`, `verify-deployer-identity.yml`, ADR-005, ADR-011.
- Visual: [sequence-bootstrap-apply.puml](sequence-bootstrap-apply.puml). Archify is not installed: no `.archify.*` outputs. Known gap, does not block approval.
- Skills used: `factory-threat-modeling` (project `.claude/skills`, factory revision `a0b00b49b3438a60741c8563c424a0982c2e6a67` per `.factory.json`) for section 8. No Terraform or CI skill exists in the catalog.
- Design only. No credential, apply, IAM change, ruleset, workflow or Terraform code is part of this phase.

## 1. Scope

In: a one-time, manually dispatched workflow that plans and applies `infra/bootstrap` for the **dev** environment, which already has bootstrap state, in two stages (`identity-add`, `identity-prune`), moving the Workload Identity provider condition and members from the slug to the numeric repository and owner IDs (README migration, ADR-011). The same plan also applies the bootstrap changes already in `infra/bootstrap` (deployer `roles/cloudtasks.queueAdmin`, planner custom role `cloudtasks.queues.getIamPolicy`) and the plan-prefix lifecycle rule on the state bucket (section 2.1). State access narrowing is deferred to a later stage.

Out: prod (see decision D1; a later ADR amendment adds a prod stage), first bootstrap of a project with no state, changes to `infra/app`, budget values, and implementation code.

Acknowledged deviation (owner to confirm at the gate): the runner service account, its key, the GitHub environment and the secrets are created outside Terraform. A plan must not manage the credential that is applying it.

## 2. Resources

### 2.1 Terraform (implementation issues, listed as the contract)

| Resource or file | Change |
| --- | --- |
| Backend configuration | **No committed backend block.** The README and ADR-005 first-bootstrap path (local state) stays valid. The workflow writes `backend_override.tf` (`terraform { backend "gcs" { bucket = "<project>-tfstate" prefix = "bootstrap" } }`) at run time, after the preflight checks, with `<project>` from the single vars file below. The generated content is part of the workflow and so of its hash. Preflight fails if the repository contains a `backend` block or any `*override.tf` in `infra/bootstrap`. |
| `infra/bootstrap/workflow/dev.vars.json` (committed, non-secret) | The single source of truth for non-secret workflow values: `project_id`, `environment`, `region`, `budget_amount`, `budget_currency`. The project ID, the state bucket name (`<project_id>-tfstate`) and the project used by `gcloud` are all derived from this file; there is no `BOOTSTRAP_PROJECT_ID` variable. The name avoids `.gitignore` (`*.tfvars` is ignored and the README says local `env/*.tfvars` stay out of Git); the JSON file is passed explicitly with `-var-file`, so it is never auto-loaded. The implementation adds a README sentence stating this file is the one committed exception and a repository check that it holds only those keys. Repository and owner IDs come from `github.repository_id` and `github.repository_owner_id`; `retain_legacy_github_bindings` comes from the stage; `billing_account_id` comes from the secret as `TF_VAR_billing_account_id`; `github_repository` keeps its default. The owner confirms the values against the local tfvars on the issue before the implementation PR merges. A mismatch with live values shows as an unexpected update and fails the guard. |
| `google_storage_bucket.state` | Add `lifecycle { prevent_destroy = true }` and a lifecycle rule scoped to prefix `bootstrap-plans/` (delete live objects at age 1 day, noncurrent versions at `days_since_noncurrent_time = 1`). This is a backstop only: lifecycle runs asynchronously and a plan can live about 2 days, so the apply job enforces plan age itself (4.2). The existing 30 day noncurrent rule stays for every other prefix. The only in-place bucket change in `identity-add`. |
| State access narrowing (planner and deployer to the `app/` prefix) | **Not part of this cutover.** `local.deployer_roles` gives the deployer project-level `roles/storage.admin`, and IAM is additive, so conditioning the bucket-level grants removes nothing; the planner's `roles/viewer` may also carry implicit bucket read, unverified. Narrowing would need the project-level storage role replaced by bucket-scoped roles and an effective-access negative test with the deployer identity, and replaces live state grants. It is a separate later issue and stage, not combined with the identity repair apply. Consequence, accepted: the stored plan and the bootstrap state are readable by the deployer (development workflows) and the planner (any same-repository PR plan job). A plan holds the billing account ID, project data and IAM members, no credential. Its integrity does not depend on confidentiality: the apply checks the SHA-256 from a job output. |
| `infra/bootstrap/.terraform.lock.hcl` | Committed. |
| `infra/bootstrap/guard/` | Per-stage guard specification, guard script, preflight static checks and tests (section 4.4). |
| `.github/CODEOWNERS` | Entries for `.github/workflows/**`, `infra/**`, `scripts/**`, `docs/architecture/adr/**` naming `issacamara`. |

No Terraform resource manages `bootstrap-runner`, its key or its roles.

### 2.2 GCP, owner created (dev only)

| Item | Definition |
| --- | --- |
| Service account | `bootstrap-runner@dev-archibot.iam.gserviceaccount.com`, display name "Bootstrap apply (temporary)", **disabled** until just before a dispatch and disabled again after each stage. |
| Project roles | `roles/serviceusage.serviceUsageAdmin`, `roles/storage.admin`, `roles/iam.workloadIdentityPoolAdmin`, `roles/iam.serviceAccountAdmin`, `roles/iam.roleAdmin`, `roles/resourcemanager.projectIamAdmin`. Each grant carries the IAM condition `request.time < timestamp("<stage start + 24 hours>")`; the conditions are re-created for each stage (an expired condition leaves a dead binding). |
| Billing account role | `roles/billing.costsManager` on the billing account (for `google_billing_budget` only). Billing account bindings may not support conditions; the disabled service account and removal at decommission are the controls. |
| Not granted | `roles/owner`, `roles/editor`, any Run, Firestore, Secret Manager, Artifact Registry or Cloud Tasks role, organization or folder roles, token creator or key admin on other accounts. |

`projectIamAdmin` lets the credential grant any role, so it is effectively a project administrator. The condition and the disabled state limit forgotten or leaked keys; they do not stop a malicious workflow during an enabled window (the runner could edit its own conditions). Against that, the guard forbids any change to the runner's own bindings, and section 4 controls what can run. The role set is confirmed by the first real plan; a missing permission fails the plan and the owner adds only the named role, recorded on the issue.

### 2.3 GitHub (owner created; the owner may use `gh api` with their own login)

| Item | Definition |
| --- | --- |
| Environment | `bootstrap-dev` only. Required reviewer `issacamara`. Prevent self-review off (accepted risk, decision D2). Deployment branches: custom policy, only `development`. Administrators may not bypass. |
| Environment secrets | `BOOTSTRAP_SA_KEY`, `BOOTSTRAP_BILLING_ACCOUNT_ID`. Environment-level only. |
| Environment variables | None. The project ID comes from the committed `workflow/dev.vars.json`. |
| Ruleset on `development` | Precondition (section 2.4). |
| Repository settings | Actions default workflow permission read-only. |

Environment secrets are not bound to a workflow file: any workflow merged to `development` that names `bootstrap-dev` can request them, and only the approval prompt, the ruleset, CODEOWNERS and the disabled service account stop it. Section 4.2 adds the pre-approval job and 4.1 the static check for other workflows.

Agents never create, read or handle these secrets, the key or the billing account value.

### 2.4 Preconditions the owner completes before creating the key

Owner actions; the agents do not create them.

1. Branch ruleset on `development`: require a pull request, block force pushes and deletion, require the repository's required status checks, no bypass actors. Required approvals stay 0 because the sole author cannot approve their own PR; CODEOWNERS is therefore advisory and visible, and the merge decision is the owner's `check_gate.py` decision on the exact head (AGENTS.md).
2. The implementation PRs (Terraform, guard, workflow, CODEOWNERS) are merged and their merge commit SHA is recorded on issue #126. From then until the last stage and decommission, `development` stays frozen at that commit: no merges (the owner holds back and defers every other merge; the ruleset is not relaxed). A change needed during the cutover is a new implementation merge, a new recorded SHA and a restart from this list. On each approval prompt the owner compares the commit SHA GitHub shows with the recorded one.
3. Environment `bootstrap-dev`, its secrets and variable created as in 2.3; the service account created disabled and its conditioned grants made.
4. Local state uploaded (section 5) and the owner's reference values confirmed against `workflow/dev.vars.json` on issue #126.
5. Only then: enable the service account and create the key (section 3).

## 3. Credential

| Aspect | Decision |
| --- | --- |
| Type | Service account JSON key of the dedicated `bootstrap-runner`. A key is chosen over an impersonated 1 hour token because it survives the two approvals. |
| Who creates | The owner, immediately before each dispatch and after the section 2.4 preconditions. One key per stage. |
| Where it lives | Environment secret `BOOTSTRAP_SA_KEY` of `bootstrap-dev` only. Never in the repository, a PR, chat, an issue or an artifact. Visible to no agent. |
| Lifetime (enforced, decision D3) | Grants expire by IAM condition 24 hours after creation, and the service account is disabled outside a dispatch window. After each stage: disable the SA and delete the key and the environment secret. A stage retried later gets a new key and new conditions. |
| Rotation | None; a retry uses a new key and the previous one is deleted first. |
| Deletion | After each stage: disable the SA, delete the key and the environment secret. After the last stage and its verification: (1) delete keys and verify with `gcloud iam service-accounts keys list` that only system-managed keys remain, (2) delete the environment secrets, (3) remove the billing-account binding of the runner and verify it with the billing account IAM policy, (4) delete the service account, (5) list the project IAM policy and remove the dangling `deleted:serviceAccount:bootstrap-runner...` members and every expired conditioned binding left by the stages, (6) delete the environment, (7) merge a PR that removes `bootstrap-apply.yml`, `infra/bootstrap/workflow/` and `infra/bootstrap/guard/` (decision D4), (8) record times on issue #126. |
| Leak response | (1) Disable the service account, (2) delete the key, (3) delete the environment secret, (4) cancel running runs, (5) read Cloud Audit Logs admin activity for the principal and compare project IAM, the provider and bucket IAM with the last reviewed plan, (6) revert unexpected changes through a reviewed plan or the owner console, (7) record on issue #126; create a new key only after the cause is understood. |

## 4. Workflow design (contract for implementation)

### 4.1 Trigger, gating and static checks

- `on: workflow_dispatch` only. Inputs: `stage` (choice `identity-add`, `identity-prune`) and `expected_commit` (the 40 character merge commit recorded on issue #126, compared by `preflight`, 4.2). No `environment` input (dev only). No `pull_request`, `pull_request_target`, `push`, `schedule` or `workflow_run`.
- Top-level `permissions: {}`; jobs add only `contents: read`. No `id-token`.
- Each job fails unless `github.ref == 'refs/heads/development'` and `github.triggering_actor == 'issacamara'` (not only `github.actor`, which stays the original actor on a re-run); the environment deployment branch rule enforces the ref a second time.
- `concurrency: group bootstrap-dev`, `cancel-in-progress: false`.
- Actions pinned to full SHAs with version comments (`checkout` with `persist-credentials: false`, `google-github-actions/auth`, `hashicorp/setup-terraform` with a pinned Terraform version and `terraform_wrapper: false`). `timeout-minutes` on every job. Terraform runs with `-input=false -no-color`.
- Inputs reach `run` steps only through `env:`. The billing account ID reaches Terraform as `TF_VAR_billing_account_id` through `env:` (never `-var=`, never interpolated in `run`).
- Terraform output never reaches the public log: `plan`, `show` and `apply` stdout and stderr are redirected to files in a runner directory removed in an `always()` step. The public summary is generated by the guard script from the JSON plan (addresses, actions, allowed attribute names), not from Terraform text.
- A repository check (in the implementation PR, extending `repository-checks`) scans every workflow, reusable workflow (`workflow_call`) and composite action. It fails on: any `environment:` whose value is not a literal other than `bootstrap-dev`, except the exact expression `${{ inputs.environment }}` on a `workflow_dispatch` input of `type: choice` whose options are within `dev` and `prod` (that is how `verify-deployer-identity.yml` is written today); any reference to `secrets.BOOTSTRAP_*` or `bootstrap-dev` outside `bootstrap-apply.yml`; `secrets: inherit` in a caller of any reusable workflow; any `workflow_call` workflow that declares an environment; and any trigger of `bootstrap-apply.yml` other than `workflow_dispatch`.

### 4.2 Jobs

**Job 1, `preflight`** (no environment, no secrets, `contents: read`). Dispatch input `expected_commit` (40 characters) is the approved implementation merge commit recorded on issue #126. The job fails unless `git rev-parse HEAD` equals it. The commit SHA already pins every file of the tree, so no separate tree or blob input is a control. For owner convenience the job also prints, as audit values only, the tree ID of `infra/bootstrap` (`git rev-parse HEAD:infra/bootstrap`) and the blob ID of `bootstrap-apply.yml`; the owner may compare them with `gh api repos/issacamara/archibot/git/trees/<commit>:infra/bootstrap`, with no Terraform involved. It then runs the plan-time static checks: no `data "external"` or `data "http"`, no `provisioner` or `local-exec`, no `terraform.tfvars*`, `*.auto.tfvars*`, `*override.tf`, `backend` block or module call in `infra/bootstrap`, a provider set equal to the lock file, and the guard's unit tests. **Limit, stated plainly:** `preflight` and this comparison live in `bootstrap-apply.yml`, the file a malicious or mistaken merge would edit; a modified workflow can omit the check. They stop accidental drift (a later commit on `development` unnoticed). **The real control** is the owner comparing the commit SHA that GitHub shows on each approval prompt (approval 1 and approval 2) with the SHA recorded on issue #126, together with `development` staying frozen (2.4 item 2) and the ruleset. A run whose SHA differs is rejected, not approved.

**Job 2, `plan`** (`needs: preflight`, `environment: bootstrap-dev`, approval 1).
1. Actor and ref checks. Authenticate with `google-github-actions/auth` (`credentials_json`, `cleanup_credentials` enabled); the implementation verifies where the key file is written (not assumed to be the runner temp directory) and deletes it in the `always()` step.
2. Write `backend_override.tf`, then run `terraform init -lockfile=readonly` once. Fail first unless `gs://dev-archibot-tfstate/bootstrap/default.tfstate` exists.
3. Run `terraform plan -out=plan.tfplan -lock-timeout=60s -var-file=workflow/dev.vars.json -var retain_legacy_github_bindings=<stage>` with output redirected; `terraform show -json plan.tfplan` into the guard.
4. Guard (4.4). On failure store nothing.
5. Upload `plan.tfplan` and a metadata object (`commit`, hashes from `preflight`, stage, plan SHA-256) to `bootstrap-plans/<run_id>-<run_attempt>.*` in the state bucket. No GitHub artifact. Print the plan SHA-256 as a job output and in the summary together with the guard-generated table: resource address and action, IAM members and roles added or removed, provider condition and mappings before and after. Print the plan creation time (UTC epoch seconds) as a second job output next to the SHA-256. The stored metadata object is an audit record only and is never read as a control (the deployer can overwrite it); the control is the plan hash plus Terraform's stale plan check (the commit is the same for every job of a run, so it is not claimed as a binding).

**Job 3, `apply`** (`needs: plan`, same environment, approval 2).
1. Actor and ref checks, auth, init, lock file.
2. Fetch the plan; fail unless its SHA-256 equals `needs.plan.outputs.plan_sha256` and the current time is at most 24 hours after `needs.plan.outputs.plan_created_epoch` (both job outputs, which the deployer cannot write; neither is read from the bucket or the metadata object). The explicit check, not the lifecycle rule, makes approval 2 after a day fail closed; the plan job is then re-run.
3. Re-run the guard on `terraform show -json` of the saved plan.
4. `terraform apply -input=false plan.tfplan`, no `-auto-approve`, no re-plan; output redirected. Terraform rejects the plan if state changed since planning.
5. Delete every generation of the plan objects explicitly (the runner may), then `terraform plan -detailed-exitcode` and require exit 0.
6. On failure keep the plan for diagnosis until the lifecycle backstop removes it (up to about 2 days).

### 4.3 Environment and prod

`bootstrap-dev` only. Adding prod means an ADR amendment with its own environment, state, runner SA and guard spec.

### 4.4 Stage guard (deny by default)

A guard specification per stage is committed in `infra/bootstrap/guard/stage-<stage>.json` and reviewed in the implementation PR. The guard reads the JSON plan in two parts. **`resource_changes`:** it fails unless every entry matches an entry in the stage specification (no-op entries for resources declared in `main.tf` and the `moved` renames, which carry `previous_address`, are explicitly allowed; every other entry must match) by address, resource type, action set and the changed attribute paths (before/after diff). Anything not listed fails, including new resource types (`google_service_account_key`, `*_iam_binding`, `*_iam_policy`, extra service accounts or pools). **`configuration`** (the root module as planned): it asserts the exact set of resource addresses and types (the ones in `main.tf`), the data blocks (only `data.google_project.this`), the provider configuration (`google` with `project`, `region`, `user_project_override`, `billing_project` only) and `required_providers` (`hashicorp/google ~> 6.0` only), and fails on any module call, any extra provider, data block or resource, and any difference from the committed expectation. With no module calls and the preflight rejection of override and tfvars files, a local module path outside `infra/bootstrap` cannot exist. Global rules in both stages:

- Never created, deleted or replaced: state bucket, pool, provider (delete or replace only), both service accounts, budget, `google_project_service.apis`.
- No resource may reference the member or email of `bootstrap-runner`, or any member outside: the deployer and planner service accounts and the two principal sets built from this run's repository ID.
- Roles on every IAM resource must be in `guard/allowed-roles.txt` (the deployer roles, `roles/viewer`, `roles/iam.workloadIdentityUser`, `roles/storage.objectAdmin`, `roles/storage.objectViewer`, the planner custom role). No IAM condition is allowed on any managed resource.
- `google_project_iam_custom_role.planner_extra`: the permission list must equal the committed list exactly (the five read permissions in `main.tf`); any added or removed permission fails.
- The provider `attribute_condition` must equal exactly `assertion.repository_id == "<github.repository_id>" && assertion.repository_owner_id == "<github.repository_owner_id>"` built from the run contexts, and `attribute_mapping` must equal the stage's exact map (below). The OIDC issuer URI must be unchanged.
- Budget attributes, region and bucket location: no change.

Stage `identity-add` (`retain_legacy_github_bindings = true`) expected set: provider update (condition and the two ID mappings; the two legacy mappings retained); create of `google_service_account_iam_member.deployer_wif_by_id` and `planner_wif_by_id`; `moved` renames of the legacy members; create of exactly `google_project_iam_member.deployer["roles/cloudtasks.queueAdmin"]` (any other missing deployer role is not expected: the plan fails the guard and a reviewed spec change is needed); update of `google_project_iam_custom_role.planner_extra` (only the added `cloudtasks.queues.getIamPolicy` permission, if live lacks it); update of `google_storage_bucket.state` limited to the lifecycle rule attribute. No delete of any resource in this stage.

Stage `identity-prune` (`false`): the only deletes are `deployer_wif[0]` and `planner_wif[0]`; the only provider update is removal of the two legacy attribute mappings (`attribute.repository`, `attribute.repository_ref`); nothing else changes.

The preflight job also runs the guard's own unit tests so a guard change is visible in the same hash.

## 5. State and locking

- Backend: GCS bucket `dev-archibot-tfstate`, prefix `bootstrap` (separate from `app`), versioned, private, uniform access, public access prevention enforced, native lock object `bootstrap/default.tflock`. Workflow concurrency group prevents parallel runs.
- Today the bootstrap state is a local file on the owner's machine (README). Chicken-and-egg: the bucket is created by the configuration that stores its state in it. For dev the bucket exists; the owner uploads the local `terraform.tfstate` once, as an object, to `gs://dev-archibot-tfstate/bootstrap/default.tfstate` (`gcloud storage cp` or console; not a Terraform command), keeping the local file as a backup. The workflow fails closed if the object is absent; the guard fails if a plan wants to create the bucket, pool, provider or service accounts (an empty or wrong state). If the local state is lost, recovery by `import` blocks is a separate reviewed decision.
- Access: runner (storage.admin, temporary), owner, deployer (project `storage.admin` today and `objectAdmin` on the bucket), planner (`objectViewer`). They are unchanged by this cutover (see 2.1 for why narrowing is deferred): the stored plan and bootstrap state are readable by the deployer and the planner and hold the billing account ID but no credential.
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
| Planner and deployer paths | A same-repository PR touching `infra/**` gets a successful `plan-dev`; Deploy dev still reads and writes `app/` state. |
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
| BT2 | Malicious or accidental edit on `development` (workflow, Terraform, guard) uses the secret, including Terraform plan-time code | High | Low | Ruleset and merge decision on the exact head, CODEOWNERS, `development` frozen at the recorded commit during the cutover, SA disabled outside a window, `preflight` `expected_commit` comparison and static checks (they only stop accidental drift, because the workflow itself could drop them), and above all the owner comparing the commit SHA on each approval prompt with issue #126; repository check that no other workflow uses the environment | Owner is the sole approver and reviewer (D2); a malicious merge is stopped only by the ruleset and the owner's SHA comparison |
| BT3 | Approval bypass or self-approval | High | Low | Required reviewer, no admin bypass, branch rule, `triggering_actor` check, ruleset precondition. Self-review is allowed by design; the two prompts and the hash comparison are the control | Accepted risk D2 |
| BT4 | Plan swap between review and apply | High | Low | SHA-256 from a job output (not read from the bucket), Terraform stale plan, 24 hour age check. The deployer and planner can read, and the deployer can write, the stored plan: tampering is caught by the hash, reading is accepted (2.1) | Confidentiality of plan contents |
| BT5 | Billing ID or plan data read by a same-repository PR plan job (planner) or a development workflow (deployer), or leaked in a public repo; deployer can also write plan and state | Medium | Medium | Plan not an artifact, no Terraform text in logs, `TF_VAR` via env, explicit deletion of all generations after apply, summary lists names only; writes by the deployer are caught by the plan SHA-256 and age from job outputs, the stale-plan check, state versioning and the drift check | Accepted: confidentiality of the plan (billing account ID, IAM members, no credential); deployer write to state is not a new capability (`projectIamAdmin`); narrowing deferred |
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

Residual accepted risks the owner accepts with the decision at the gate:

- R1: sole approver with self-review off (D2). The compensating controls are the ruleset, the frozen `development`, and the owner's comparison of the commit SHA on each approval prompt with issue #126 (the `preflight` check inside the workflow does not protect against a malicious edit). With 0 required approvals any writer with green CI could merge to `development` before the freeze.
- R2: CODEOWNERS is advisory (the sole author cannot approve their own PR).
- R3: while enabled, the runner is effectively a project administrator and can edit its own conditions; the controls are the short window, the disabled service account, the approvals and the guard.
- R4: the deployer (development workflows, project `storage.admin`) can read **and write** the bootstrap state and the stored plan, and the planner can read them (billing account ID and IAM members, no credential). Plan integrity does not rest on write protection: the apply fails unless the plan SHA-256 equals the job output, the job output also carries the creation time, and Terraform rejects a stale plan. A tampered or replaced state object is a different risk: the deployer already holds `projectIamAdmin`, so it is not a new capability; the state is versioned and the post-apply drift check must exit 0. Narrowing is a later issue.

Still open:
1. Confirm the deviation that the runner service account, key, environment and secrets are managed outside Terraform.
2. Confirm the dev local bootstrap state file still exists; if lost, recovery needs a separate decision.
3. When prod bootstrap is needed: pre-created bucket plus `import` stage, or manual owner step.

## 11. Suggested implementation breakdown (for Orchestration)

1. Terraform: `prevent_destroy`, plan prefix lifecycle rule, lock file, `workflow/dev.vars.json`, README changes (the committed vars file exception, the workflow-written backend override, the planner custom role has five permissions not four). Also the stale comment in `infra/bootstrap/versions.tf` ("applied once by the owner ... State is local"), which is code and so not changed in this design PR.
2. Guard: stage specs, `configuration` assertions, allowlists, script, preflight static and hash checks, tests.
3. Workflow `bootstrap-apply.yml`, `.github/CODEOWNERS`, repository check for other workflows, reusable workflows and composite actions using the environment, workflow tests.
4. Owner runbook: ruleset, environment, runner SA and conditioned grants, state upload, dispatch, verify, decommission, workflow removal PR.

The cutover itself (key creation and dispatches) is an owner-approved operation after those issues merge and the section 2.4 preconditions are met.
5. Separate later issue (not part of the cutover): state access narrowing, replacing the deployer's project-level `roles/storage.admin` with bucket-scoped roles, with an effective-access negative test for the deployer and planner.
