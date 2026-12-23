# Design: apply infra/bootstrap from GitHub Actions

## Identity and status

- Decision record: [ADR-012 (bootstrap)](adr/ADR-012-bootstrap-apply-from-github-actions.md). Issue #126, PR #127. Amends ADR-005 (bootstrap apply path only). Amended by [ADR-013](adr/ADR-013-bootstrap-apply-registration-stub-on-main.md) (issue #151): the workflow must be registered on the default branch; see section 12. Wherever this document says ADR-012 it means the bootstrap one (`docs/architecture/adr/ADR-012-bootstrap-apply-from-github-actions.md`), not `docs/architecture/evaluation/ADR-012-evaluation-runs.md`.
- Revision 4, addressing QA findings F1 to F11 (revision 2), N1 to N9 (revision 3) and M1 to M6 (revision 4). Base: `origin/development` at `b74064f6f6af5d96f40412c7290f361eb170a143`. The current head SHA is in the PR. Inputs: README "Bootstrap infrastructure", `infra/bootstrap`, `verify-deployer-identity.yml`, ADR-005, ADR-011.
- Visual: [sequence-bootstrap-apply.puml](sequence-bootstrap-apply.puml). Archify is not installed: no `.archify.*` outputs. Known gap, does not block approval.
- Skills used: `factory-threat-modeling` (project `.claude/skills`, factory revision `a0b00b49b3438a60741c8563c424a0982c2e6a67` per `.factory.json`) for section 8. No Terraform or CI skill exists in the catalog.
- Revision 5 (issue #151, combined QA finding H1 of PR #150): adds section 12 and the corrections in sections 4.1, 6, 8 and 10. Sections 1 to 11 are otherwise unchanged from the approved revision 4.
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
- Correction (ADR-013, section 12.10): these guards are a property of the `development` copy of the file. They do not stop a user with write access from dispatching another ref and running that ref's own file; the environment deployment branch policy (`development` only) and the ruleset are the primary controls against that. The workflow must also be registered on the default branch (section 12) before it can be dispatched at all.
- `concurrency: group bootstrap-dev`, `cancel-in-progress: false`.
- Actions pinned to full SHAs with version comments (`checkout` with `persist-credentials: false`, `google-github-actions/auth`, `hashicorp/setup-terraform` with a pinned Terraform version and `terraform_wrapper: false`). `timeout-minutes` on every job. Terraform runs with `-input=false -no-color`.
- Inputs reach `run` steps only through `env:`. The billing account ID reaches Terraform as `TF_VAR_billing_account_id` through `env:` (never `-var=`, never interpolated in `run`).
- Terraform output never reaches the public log: `plan`, `show` and `apply` stdout and stderr are redirected to files in a runner directory removed in an `always()` step. The public summary is generated by the guard script from the JSON plan (addresses, actions, allowed attribute names), not from Terraform text.
- A repository check (in the implementation PR, extending `repository-checks`) scans every workflow, reusable workflow (`workflow_call`) and composite action. It fails on: any `environment:` whose value is not a literal other than `bootstrap-dev`, except the exact expression `${{ inputs.environment }}` on a `workflow_dispatch` input of `type: choice` whose options are within `dev` and `prod` (that is how `verify-deployer-identity.yml` is written today); any reference to `secrets.BOOTSTRAP_*` or `bootstrap-dev` outside `bootstrap-apply.yml`; `secrets: inherit` in a caller of any reusable workflow; any `workflow_call` workflow that declares an environment; and any trigger of `bootstrap-apply.yml` other than `workflow_dispatch`.

### 4.2 Jobs

**Job 1, `preflight`** (no environment, no secrets, `contents: read`). Dispatch input `expected_commit` (40 characters) is the approved implementation merge commit recorded on issue #126. The job first asserts that `GITHUB_WORKFLOW_SHA`, `GITHUB_SHA` and `expected_commit` are identical 40 lowercase hex values (12.6), then fails unless `git rev-parse HEAD` equals it. The commit SHA already pins every file of the tree, so no separate tree or blob input is a control. For owner convenience the job also prints, as audit values only, the tree ID of `infra/bootstrap` (`git rev-parse HEAD:infra/bootstrap`) and the blob ID of `bootstrap-apply.yml`; the owner may compare them with `gh api repos/issacamara/archibot/git/trees/<commit>:infra/bootstrap`, with no Terraform involved. It then runs the plan-time static checks: no `data "external"` or `data "http"`, no `provisioner` or `local-exec`, no `terraform.tfvars*`, `*.auto.tfvars*`, `*override.tf`, `backend` block or module call in `infra/bootstrap`, a provider set equal to the lock file, and the guard's unit tests. **Limit, stated plainly:** `preflight` and this comparison live in `bootstrap-apply.yml`, the file a malicious or mistaken merge would edit; a modified workflow can omit the check. They stop accidental drift (a later commit on `development` unnoticed). **The real control** is the owner comparing the commit SHA that GitHub shows on each approval prompt (approval 1 and approval 2) with the SHA recorded on issue #126, together with `development` staying frozen (2.4 item 2) and the ruleset. A run whose SHA differs is rejected, not approved.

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

Stage `identity-add` (`retain_legacy_github_bindings = true`) expected set: provider update (condition and the two ID mappings; the two legacy mappings retained); create of `google_service_account_iam_member.deployer_wif_by_id` and `planner_wif_by_id`; `moved` renames of the legacy members; create of exactly the `google_project_iam_member.deployer` entries for `roles/cloudtasks.queueAdmin`, `roles/logging.configWriter`, `roles/monitoring.alertPolicyEditor` and `roles/monitoring.notificationChannelEditor`, which were in `main.tf` but not yet applied to dev (issue #168; any other missing deployer role is not expected: the plan fails the guard and a reviewed spec change is needed); update of `google_project_iam_custom_role.planner_extra` (only the added `cloudtasks.queues.getIamPolicy` permission, if live lacks it); update of `google_storage_bucket.state` limited to the lifecycle rule attribute. No delete of any resource in this stage.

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
| Verify deployer identity | Dispatch with `dev` on `development` after each stage; require an executed, successful auth job. `verify-deployer-identity.yml` is also unregistered (404) until it is on `main`; unless the owner extends the stub (section 12.11, Q1), use the documented fallback: the authentication step of a normal `Deploy dev` run. |
| Registration and dry run | Section 12.6: `bootstrap-apply.yml` listed by `gh api .../actions/workflows`, the stub blob on `main` equals the approved blob, and a dry-run dispatch with `--ref development` and a zero `expected_commit` runs the `development` copy (jobs `preflight`, `plan`, `apply`) and stops at `preflight`. |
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
| BT13 | Registration stub on `main` is edited into a real workflow or used as an alternate entry point | High | Low | Stub has no secret, environment, permission or input use and always fails; any edit is a change to `main` (protection, exact-head production decision, blob ID pinned in the approval and re-checked by runbook precondition and QA); disabling the workflow is the kill switch | Depends on `main` protection (`enforce_admins` false today) |
| BT14 | A user with write access dispatches another ref and runs that ref's copy of `bootstrap-apply.yml` | High | Low | Not new (a pushed branch with a `push` trigger already runs). The secret exists only in environment `bootstrap-dev`, whose deployment branch policy allows only `development`; merges to `development` go through the ruleset and the merge decision; no repository-level secret holds the key | Environment policy and ruleset must be in place (owner preconditions 1 and 4) |
| BT15 | Push of the stub to `main` starts `deploy-prod` and applies prod Terraform | High | Low | G1 to G3 (section 12.5): owner checks the `PROD_*` variables and `prod` reviewers, squash merge (no `HEAD^2`, fails at step 2 before any GCP step), `[skip ci]` in the merge message; precedent run 50550941137 was a green `SKIPPED` | Variables and environment settings unreadable by agents; owner confirms |
| BT16 | A run of the wrong copy (stub or another ref) is taken for the real run | Medium | Low | Stub always fails; the runbook checks `head_branch`, `head_sha` equals the recorded SHA, jobs `preflight`/`plan`/`apply`, and the approval prompt's commit SHA; run lookup filters `--branch development` | None material |

## 9. Test strategy and acceptance

| Criterion | Evidence |
| --- | --- |
| AC-1 ADR, design, visual, Terraform and GitHub resources | This PR: ADR-012 (bootstrap), this document, the `.puml`. Archify visual gap recorded. |
| AC-2 Owner approval | Decision comment by `issacamara` naming the full head SHA; `check_gate.py` confirms. |
| Implementation (later issues) | Guard unit tests with fixture plan JSON (expected plans per stage; forbidden delete; forbidden role; custom role permission added; condition weakened; new key resource; bucket update outside expected; empty state); `terraform fmt`, `validate`, `tflint`, `trivy config`, `terraform test`; actionlint; a test that the workflow has only `workflow_dispatch`, top-level `permissions: {}`, SHA-pinned actions, no `${{ }}` in `run`, `triggering_actor` checks and no other workflow references `bootstrap-dev`. The first real plan is the integration test and is approved by the owner. |

## 10. Working defaults and open questions for the owner

The coordinator applied these defaults pending the owner's answer. Each is an owner decision to confirm at the gate.

- D1: prod is out of scope; no prod input or environment. Prod stays a later ADR amendment. (Previously open question 1; the first bootstrap of a project without state remains undecided.)
- D2: "prevent self-review" off on `bootstrap-dev`. Accepted risk: the sole reviewer approves their own dispatch. Mitigated by the pre-approval hash job, the `development` ruleset and CODEOWNERS.
- D3: key lifetime enforced by IAM condition expiry on the runner's grants and a service account disabled between stages, not by process alone.
- D4: the workflow is removed after the cutover.
- D5 (ADR-013, owner option B): an inert registration stub of the workflow is delivered to `main` by a separately approved production-promotion-class PR (section 12) and removed at decommission with the real workflow. Open questions for the owner: section 12.11.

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

## 12. Default-branch registration of the workflow (ADR-013, issue #151)

Decision record: [ADR-013](adr/ADR-013-bootstrap-apply-registration-stub-on-main.md) (the evidence table, mitigation, failure handling and security re-assessment are there; this section is the implementable contract). Source finding: combined QA H1 on PR #150. Owner decision: option B.

### 12.1 Requirement

`workflow_dispatch` workflows are registered from the default branch (`main`). Until `.github/workflows/bootstrap-apply.yml` exists on `main`, `gh workflow run bootstrap-apply.yml`, `gh run list --workflow bootstrap-apply.yml` and the REST calls on `/actions/workflows/bootstrap-apply.yml` return 404 (`verify-deployer-identity.yml` is in exactly that state today). A dispatch with `--ref development` runs the file at `development`; the file on `main` only registers the workflow. That last statement is the documented behaviour and is verified by the tests in 12.6 before the owner relies on it.

### 12.2 The stub (exact content, blob ID `9398e91b4a6224305e4cfc8fb9e031f90e08238b`)

Properties: same `name`, same single trigger `workflow_dispatch`, same inputs (names, types, options, descriptions) as the real workflow; `permissions: {}` at both levels; one job, one step, no `uses`, no checkout, no environment, no secret, no `${{ }}` expression at all (nothing to inject into); the step always exits 1. No `concurrency` group (it must never queue behind or cancel a real run). It does not need the actor or ref guards: whatever the ref or actor, a run does nothing and ends red. A succeeding no-op was rejected because a green run on `main` is ambiguous; this design also stays safe if `--ref main` is dispatched.

```yaml
# Registration stub (ADR-013, docs/architecture/adr/ADR-013-bootstrap-apply-registration-stub-on-main.md).
# This file exists on the default branch only so that GitHub registers the Bootstrap apply workflow for
# workflow_dispatch. The real workflow is the copy on development: dispatch it with --ref development.
# The stub cannot do anything: no secrets, no environment, no permissions, no checkout, no input is used,
# and its only job always fails, so a run of this file (for example --ref main) is never mistaken for success.
# Keep name, trigger and inputs identical to the copy on development. Change this file only through a
# separately approved pull request into main (ADR-013).
name: Bootstrap apply

on:
  workflow_dispatch:
    inputs:
      stage:
        description: Bootstrap stage to plan and apply
        required: true
        type: choice
        options:
          - identity-add
          - identity-prune
      expected_commit:
        description: Approved implementation merge commit recorded on issue 126 (40 lowercase hex characters)
        required: true
        type: string

permissions: {}

jobs:
  registration-stub:
    runs-on: ubuntu-latest
    timeout-minutes: 2
    permissions: {}
    steps:
      - name: Refuse to run
        run: |
          echo "::error::This is the registration stub on main and it never does anything. Dispatch the real workflow with --ref development."
          exit 1
```

The stub text is the contract. QA compares it byte for byte with the file in the delivery PR (`git hash-object .github/workflows/bootstrap-apply.yml` must print the blob ID above) and runs `actionlint` and `python scripts/check_bootstrap_workflows.py <tree>` on it (all pass on this text, run locally by the architect: actionlint 1.7.12, actionlint 1.7.7 (`actionlint-py==1.7.7.23`; this is the version `main`'s `repository-checks` pins, so the stub must pass the older linter too) and the repository check).

### 12.3 What the stub does and does not change

Dispatch of the stub (any ref or actor): one job, red, no effect. Dispatch of `--ref development`: the real jobs `preflight`, `plan`, `apply` and their guards, environment, approvals and secrets are exactly as in sections 4 to 7. The stub adds no secret, environment, permission or trigger. Nothing in sections 2 to 7 changes except the registration precondition (12.8) and the corrections listed in 12.10.

### 12.4 Delivery to `main`

One Implementation issue (12.12, issue 4) builds one PR from `main`:

- Worktree from the current `origin/main` tip (detached), branch `issue/<n>` pushed temporarily, PR **base `main`**. It must not contain development content, must not edit `deploy-prod.yml` or any other file and adds exactly one file: `git diff --name-status origin/main...HEAD` prints only `A .github/workflows/bootstrap-apply.yml`. Never merge `development` or `epic/*` into this branch.
- Use the repository PR template. The PR is production-promotion class: it carries the stub blob ID, the G1 results (12.5), the verification plan (12.6) and the rollback (ADR-013).
- QA recommends, then the owner records an exact-head decision with gate `production` (`python scripts/check_gate.py <pr> --gate production --approver issacamara`); a stale head needs a new decision.
- The PR is merged by the owner, or by the coordinator acting on the owner's recorded exact-head decision (AGENTS.md). `main` requires 1 approving review that the sole author cannot give and `enforce_admins` is false: any administrator bypass or repository setting change is the **owner's own act** after answering Q3; no agent bypasses branch protection or changes the setting.
- Merge method: **squash**, never a merge commit and never rebase, with the skip marker in the squash commit message only. The exact commands (`gh pr merge <N> --squash --match-head-commit <sha> --subject "... [skip ci]" --body "[skip ci]"`, and the REST equivalent `gh api -X PUT repos/issacamara/archibot/pulls/<N>/merge -f merge_method=squash -f commit_title=... -f commit_message='[skip ci]' -f sha=<head>` because `gh pr` uses GraphQL, which agent sessions cannot reach) are in ADR-013, mitigation G2. The owner must not use the UI's remembered merge method. This is the one explicit exception to the README rule that production PRs use a merge commit (the stub PR is not a promotion and has no `HEAD^2` on purpose; the README says so).

### 12.5 What a stub-only push to `main` triggers, and the mitigation

Evidence and the full table are in ADR-013. In short: a push to `main` starts `deploy-prod` (job `deploy`, environment `prod`) and `repository-checks`. Run 50550941137 (the #77 push) shows the unconfigured case is a green `SKIPPED`. With a merge commit the `HEAD^2` guard of `scripts/deploy_prod.py` would pass for a main-based stub branch and, if the prod variables were set and `PROD_SECRETS_READY` were not `true`, the job would plan and apply `infra/app` to prod. With squash the guard fails at step 2, before any GCP step. Gates:

- G1 owner check before approval, all scopes that can reach the `deploy` job: repository variables (`gh variable list --repo issacamara/archibot`), the `prod` environment's variables (`gh variable list --repo issacamara/archibot --env prod` or `gh api repos/issacamara/archibot/environments/prod/variables`), `prod` secret names for completeness (`gh secret list --repo issacamara/archibot --env prod`; deploy-prod reads none) and its protection (`gh api repos/issacamara/archibot/environments/prod --jq '{protection_rules, deployment_branch_policy}'`). The repository belongs to a user account, so organization variables do not apply. Agents cannot read any of these (HTTP 403 from the proxy); the owner records the result on issue #151. Pass (stricter than the run condition, which also needs `DEV_GCP_PROJECT_ID` per `REQUIRED_VARS` in `scripts/deploy_prod.py`, normally set for the dev deploy): none of the four `PROD_*` variables exists at either scope, or `prod` has a required reviewer and the owner relies on rejecting the run (Q2). Exact state in which a merge commit would plan and apply prod Terraform: merge commit, all five variables of `REQUIRED_VARS` (the four `PROD_*` variables and `DEV_GCP_PROJECT_ID`) non-empty, and `PROD_SECRETS_READY` not `true` or the IAP client ID empty. The stub PR is never merged with a merge commit.
- G2 squash merge with the explicit command of ADR-013, never a merge commit.
- G3 `[skip ci]` in the squash commit message only (not in the PR head).
- G4 optional: `gh workflow disable deploy-prod.yml` just before the merge and `gh workflow enable deploy-prod.yml` after verification (owner action; re-enable and `gh workflow list --all` confirmation recorded on #151; a forgotten re-enable also disables the hotfix path).

After the merge: `gh run list --repo issacamara/archibot --workflow deploy-prod.yml --branch main --limit 3` shows either no run for the squash SHA or one red run that stopped at "Resolve development commit (HEAD^2)". A waiting run is rejected, never approved.

### 12.6 Verification of registration and of the dispatched copy

T0 (scratch repository, **mandatory** before the stub PR is delivered; Q6 is decided as mandatory pending the owner's confirmation) must show, on a scratch default branch whose stub arrived by a `[skip ci]` squash: (i) the workflow is registered and dispatchable without any run; (ii) with an input defined only in the ref's copy, which copy runs and whether the API accepts that input (and the reverse), which settles the input rule of 12.9; (iii) a ref-copy run's own `github.sha` and `github.workflow_sha`. T1 (this repository, harmless dry run with a zero `expected_commit` that stops at `preflight`, before any environment, secret or GCP call), T2 (every real dispatch) and T3 (drift test) are defined in ADR-013, section "Verification", where T0 is specified step by step. Agents never dispatch. If T0 or T1 shows the stub ran or the inputs were rejected, nothing has been applied and the owner chooses fallback F1 or F2 (ADR-013, Decision 7).

**Run-identity assertion (Q5, issue #164).** T0 (iii), recorded by the owner on issue #159 (https://github.com/issacamara/archibot/issues/159#issuecomment-7967299646), showed for a `--ref development` dispatch that `github.sha` and `github.workflow_sha` were both the tip of the dispatched ref (`01836d2d9756520c6328b5938089e8f7a59ead6e`), so the assertion holds in the intended path and fails for any other copy (for example the stub on `main`, whose `workflow_sha` would be a `main` commit) or another ref. The rule lives in one place, `check_run_identity` in `infra/bootstrap/guard/preflight.py`, enabled by `--require-run-identity` in the workflow step "Run the bootstrap preflight". The step passes `GITHUB_WORKFLOW_SHA` (`github.workflow_sha`), `GITHUB_SHA` (`github.sha`) and `EXPECTED_COMMIT` (`inputs.expected_commit`) through `env:`, with no expression inside `run`. It is the first check of the script: all three values must each be exactly 40 lowercase hex characters and identical, otherwise exit status 1 with `FAIL [run-identity]` (malformed or empty values are named but not echoed). It runs in `preflight`, which has no environment and no secret, so a failure leaves `plan` and `apply` skipped. This is still an accidental-drift check, not the control (it lives in the file a bad merge would edit); the control stays the owner's comparison of the commit SHA on each approval prompt. The T1 dry run (zero `expected_commit`) now stops with `FAIL [run-identity]` (the zero value differs from `GITHUB_SHA`), still in `preflight`, with `plan` and `apply` skipped. `scripts/check_bootstrap_workflows.py` (`check_apply_preflight`) and `tests/test_bootstrap_apply_workflow.py` fail if the step, its flag or its `env:` values are removed.

### 12.7 Dispatch and run lookup that work after registration

```sh
export GH_REPO=issacamara/archibot
# registration: one entry, state active, path on main, and the approved stub blob
gh api "repos/$GH_REPO/actions/workflows" --jq '.workflows[] | select(.path==".github/workflows/bootstrap-apply.yml") | {id,name,state}'
gh api "repos/$GH_REPO/contents/.github/workflows/bootstrap-apply.yml?ref=main" --jq .sha     # 9398e91b4a6224305e4cfc8fb9e031f90e08238b
# idle check (all refs, stub runs included)
for S in in_progress queued waiting; do gh run list --repo "$GH_REPO" --workflow bootstrap-apply.yml --status "$S"; done
# newest real run id: always filter by branch, so a stub run on main is never picked
gh run list --repo "$GH_REPO" --workflow bootstrap-apply.yml --branch development --event workflow_dispatch --limit 1 --json databaseId --jq '.[0].databaseId // 0'
# dispatch
gh workflow run bootstrap-apply.yml --repo "$GH_REPO" --ref development -f stage="$STAGE" -f expected_commit="$RECORDED_SHA"
# identity of the run: branch development, head SHA equals the recorded SHA, jobs preflight/plan/apply (no registration-stub)
gh run view "$RUN_ID" --repo "$GH_REPO" --json headBranch,headSha,jobs --jq '{headBranch,headSha,jobs:[.jobs[].name]}'
```

Preconditions the runbook adds before the first dispatch: workflow listed and `active`, stub blob on `main` equals the approved blob (the commit the stub was delivered in is recorded on issue #126), T1 passed.

### 12.8 Exact runbook changes (issue #137, `docs/operations/runbook-archibot.md` section 2.1)

1. 2.1 "Sources": add ADR-013 by full path and `docs/architecture/bootstrap-apply-design.md` section 12; say that `bootstrap-apply.yml` on `development` is the workflow that runs and the copy on `main` is an inert stub.
2. 2.1.1: new precondition, placed before the state upload and before item 9 (the key): "Workflow registered on the default branch via the stub on `main`", with the three read-only commands of 12.7 (registration listing, stub blob equals the approved blob, T1 dry run result recorded on issue #126), and the rule that no key is created until it passes.
3. 2.1.1 item 3 (freeze): state that the stub is a change to `main` and does not move the freeze SHA; and that the main-to-development sync (12.9) must be completed before the SHA is recorded or after decommission, never during the freeze.
4. 2.1.3 steps 1 and 3 (and the same `gh run list` loops in 2.1.4 and the cancel step): keep `gh run list --workflow bootstrap-apply.yml --status <S>` for the idle check; for the newest-run lookup (`PREV_ID`, `wait_new_run`) add `--branch development`; after `gh run view`, also require `headBranch` `development` and that the job names are `preflight`, `plan`, `apply`.
5. 2.1.3 step 3 failure text: add "workflow not found (404): the stub is not on `main` or is disabled; do not proceed".
6. 2.1.5 verification table: the `verify-deployer-identity.yml` row states it is unregistered until the owner extends the stub (12.11 Q1) and gives the `Deploy dev` authentication step as the documented fallback; the new "Registration and dry run" row of section 6.
7. 2.1.6 decommission: add the stub (12.9): disable or remove it with the real workflow; record when it leaves `main`.
8. Source table at the end of the runbook: replace "`bootstrap-apply.yml` on `epic/128` at 10f9232" by the merged commit on `development` and add the stub blob ID (finding L4).

### 12.9 Real promotion, conflicts, ordering and decommission

- The real file and the stub are the same path with the same name, trigger and input definitions; the real file is a superset (jobs, concurrency, guards). Input names, types and options must stay equal between them (T3); a change of the real inputs requires the stub PR first **unless T0 (ii) records that the API validates inputs only against the dispatched ref's copy**. T0 settles this before delivery; the rule is the strict one until then.
- `main` and `development` have diverged: `main` has exactly three commits that `development` lacks (`f95b33e` "Document the sole project approver", `fd21a2a` "Rename archivist to archibot" and `47ce265` the merge of #77; the rename causes the conflicts), and `git merge-tree --write-tree origin/main origin/development` reports 33 conflicts on 2026-12-22. `deploy-prod` also requires `HEAD^{tree}` equal to `HEAD^2^{tree}`. The standard post-promotion sync (operating guide: sync main back into development) is therefore needed before the first promotion regardless of this decision (Q4: who owns it). The stub adds one add/add on `.github/workflows/bootstrap-apply.yml`, resolved by keeping the `development` file; nothing else is special.
- Ordering: epic PR #150 into `development` first; then the main-to-development sync (resolves the stub and the rename); then record the freeze SHA; the stub can be delivered to `main` at any time before the first dispatch (it does not depend on #150; T1 does). The sync must never overlap the freeze.
- Decommission (#139, extended): (1) the PR into `development` removes the real workflow, `workflow/` and `guard/` as designed; (2) the stub leaves `main` with the next approved promotion: in the sync PR the merge deletes the stub file in `development`'s side, so the promotion then removes it from `main` and the tree check passes; if no promotion is planned soon, a main-based removal PR with the same gating (12.4, G1 to G3) removes it; until then it is inert and disclosed; (3) the owner may disable the workflow (`gh workflow disable`) as the immediate switch-off.
- If the real workflow is ever promoted to `main` before decommission, it replaces the stub by the ordinary promotion merge; no special handling beyond the sync.

### 12.10 Security re-assessment (threat model additions BT13 to BT16 in section 8)

Registration changes which file is *named* by the dispatch API, not which file *runs*: the file at the dispatched ref runs. Claims re-checked: (a) the actor and ref guards in the real file protect the real copy only; another ref's copy is never constrained by them; (b) the environment `bootstrap-dev` allows only `development`, so another ref's copy cannot obtain `BOOTSTRAP_SA_KEY` (verified by owner precondition 4 and runbook 2.1.1); (c) merges to `development` are controlled by the ruleset, the exact-head decision and CODEOWNERS, as before; (d) a write-access user could already run arbitrary workflow code from a branch with a `push` trigger, so the stub creates no capability; (e) the stub cannot be a bypass: no secret, environment, permission or input use, always red. ADR-012 (bootstrap) item 1 is read with (a) and (b). Not relied on: `github.workflow_sha` semantics (not readable here); the runbook checks the run's `headSha`. Hardening (Q5, answered yes, issue #164): `preflight` asserts that `GITHUB_WORKFLOW_SHA`, `GITHUB_SHA` and `expected_commit` are identical 40 lowercase hex values and fails closed otherwise (see 12.6, T0 (iii) result).

### 12.11 Open questions for the owner (unanswered ones keep the architecture gate open)

- Q1: Include a second stub for `verify-deployer-identity.yml` (same mechanism, same PR)? Recommendation: no; use the documented fallback (a normal `Deploy dev` authentication step, which is a real dev deploy: Terraform plan and apply, image build and traffic shift, so it needs its own owner authorisation) and keep the stub PR to one file. If yes, the stub keeps the same `environment` choice input and always fails, and its prod verification stays unavailable until promotion.
- Q2: Are the four `PROD_*` variables (`PROD_GCP_WIF_PROVIDER`, `PROD_GCP_DEPLOYER_SA`, `PROD_GCP_PROJECT_ID`, `PROD_OWNER_EMAIL`; the fifth required variable, `DEV_GCP_PROJECT_ID`, is normally set) unset at both scopes (repository and environment `prod`), and does `prod` have a required reviewer? (G1; agents cannot read them.) If the variables are set and `prod` has no reviewer, how do you want the stub delivered?
- Q3: `main` requires 1 approving review, which the sole author cannot give, and `enforce_admins` is false. How should the stub PR be merged (administrator bypass for this one PR, or a repository setting change)? Agents do not bypass it.
- Q4: Who owns and when does the main-to-development sync (33 conflicts, rename of #77) happen, given the freeze rule? Recommendation: after PR #150 and before the freeze SHA is recorded, as its own issue.
- Q5: (T0 (iii) records `github.workflow_sha` first.) Add the optional preflight assertion on `GITHUB_WORKFLOW_SHA` (changes the real workflow and its audit blob, so only before the freeze SHA is recorded)? Recommendation: yes if the sync and M1 sweep are done at the same time, otherwise no. **Answered: yes** (owner, in chat on 2026-12-22: "do Q5 first, then start the sync"); T0 (iii) evidence: https://github.com/issacamara/archibot/issues/159#issuecomment-7967299646. Delivered by issue #164; see 12.6.
- Q6: T0 (scratch-repository test) is decided as **mandatory** before the stub PR is delivered, pending your confirmation; T1 alone is not accepted as proof because a failure would then need a second gated PR into `main`.
- Q7: Confirm the fallback reading: F1 (full promotion, new ADR) and F2 (local Terraform, ADR-005) if T0 or T1 fails.
- Q8: This PR targets `epic/128`, so PR #150's head changes and its combined-QA approval, if any, becomes stale. Confirm that #150 is re-QA'd and re-approved at the new head.

### 12.12 Small issues for Orchestration (not created by this phase)

Dependencies: the architecture PR for #151 is approved and merged first. Lane for all: not `lane:fast` (workflow, security and production-class changes are excluded from the fast lane); issues 1 to 3 and 5 to 6 go into `epic/128` before #150 merges; issue 4 goes into `main`.

1. **M1: disambiguate ADR-012 mentions.** Replace bare "ADR-012" with the full path or "ADR-012 (bootstrap)" in: `.github/workflows/bootstrap-apply.yml` header, `infra/bootstrap/guard/README.md`, `guard.py`, `preflight.py`, `infra/bootstrap/main.tf`, `infra/bootstrap/versions.tf`, `infra/bootstrap/tests/state-bucket.tftest.hcl`, `tests/test_infra_bootstrap_state_bucket.py`, `tests/test_bootstrap_apply_workflow.py`; and cite the evaluation ADR by its full path in `infra/app/worker.tf` and `scripts/deploy_worker.py`. README line 62 is done by this PR. ACs: no behaviour change (comments and docstrings only); every remaining `ADR-012` in the repository is either a full path or carries the word bootstrap or evaluation; `pytest` and `actionlint` stay green. Dependency and warning: the files under `infra/bootstrap` and the workflow change the preflight audit tree and blob; do this **before** the freeze SHA is recorded and recompute the audit values in the runbook and on issue #126, or defer the code-comment part to the decommission and do only the docs now (owner chooses; recommended: do it now with issue 5).
2. **L1: refresh epic #128.** Tick the merged child boxes (#129 to #137) with PR links, add evidence links, correct the shared-files line (`runbook-archibot.md`, not `runbook-archibot.md`), add this decision (#151, ADR-013) and the stub issue as a child, and record the freeze-order rule of 12.9. ACs: checklist matches GitHub state; no stale file names.
3. **L3 and H1 in the PR #150 body.** List the undisclosed change to `infra/bootstrap/tests/github-identity.tftest.hcl` (`command = apply` to `plan`, `override_during = plan`, Terraform 1.11 or newer) and record the default-branch dispatch precondition with a link to ADR-013. ACs: body lists every changed file group; links resolve. Depends on this PR.
4. **Stub delivery PR into `main`** (Implementation, production-promotion class, 12.4). ACs: AC-1 the diff is only `A .github/workflows/bootstrap-apply.yml` with blob `9398e91b4a6224305e4cfc8fb9e031f90e08238b`; AC-2 `actionlint` and `scripts/check_bootstrap_workflows.py` pass on it; AC-3 the PR records G1 to G3 (and the G4 choice), the T0 result, the T1 plan and the rollback; AC-4 QA recommendation, then the owner's exact-head production decision confirmed by `check_gate.py --gate production`; AC-5 **T0 passed and recorded** (design 12.6, ADR-013; the T0 owner steps are part of this issue's runbook text, so no separate issue) before the PR goes to the owner's decision; AC-6 G1 (all scopes), G2 (squash command) and G3 recorded, G4 decision recorded; AC-7 after merge the registration listing and the blob check pass and the `deploy-prod` run for the squash SHA is absent or red at step 2, recorded on #151 and #126. Depends on: this PR approved; owner answers to Q2 and Q3. Agents do not dispatch and do not merge.
5. **Runbook, README and design fixes (#137 follow-up) and L4.** Apply 12.8 exactly; replace the pre-merge SHA `10f9232` in the runbook source table by the merged commit; reword the comment `The 30 day rule above remains for every other prefix` in `infra/bootstrap/main.tf` (line 77; QA named the README, the text is in `main.tf`) to say that it applies to every prefix except `bootstrap-plans/`, which has its own 1 day rules. ACs: every command of 12.7 appears in the runbook where 12.8 says; `check_bootstrap_*` and tests green. Depends on: this PR; issue 1 if both touch `main.tf` (do them in one PR to keep the audit values to a single change).
6. **T3 drift test.** A test that parses the stub block of this document (section 12.2) and `.github/workflows/bootstrap-apply.yml` and fails if `name`, `on` or `inputs` differ, if the stub has a `uses`, `environment`, `secrets`, `${{`, any other trigger or non-empty `permissions`. ACs: test fails on each mutation, passes on the pair. Depends on: this PR.
7. **Main-to-development sync** (Q4): reconcile `main` into `development` (33 conflicts, plus the stub add/add resolved to keep the `development` file) before the freeze SHA is recorded. ACs: promotion dry check `git merge-tree` shows no conflicts and `HEAD^{tree}` equals `HEAD^2^{tree}` for a trial merge; the freeze SHA is recorded after it. Depends on: #150 merged and the owner's answer to Q4.
8. **Decommission update (#139).** Add the stub removal path of 12.9 and `gh workflow disable`. ACs: the checklist lists the stub removal and records when the stub leaves `main`. Depends on: this PR.
9. **Done in issue #164 (Q5 answered yes):** preflight assertion `GITHUB_WORKFLOW_SHA` equals `GITHUB_SHA` and `expected_commit`, with guard tests. Depends on: this PR; must precede the freeze SHA.
