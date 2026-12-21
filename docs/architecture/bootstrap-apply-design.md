# Design: apply infra/bootstrap from GitHub Actions

## Identity and status

- Decision record: [ADR-012](adr/ADR-012-bootstrap-apply-from-github-actions.md). Issue #126. Amends ADR-005 (bootstrap apply path only).
- Base: `origin/development` at `b74064f6f6af5d96f40412c7290f361eb170a143`. Inputs: README "Bootstrap infrastructure", `infra/bootstrap`, `.github/workflows/verify-deployer-identity.yml`, ADR-005, ADR-011.
- Visual: [sequence-bootstrap-apply.puml](sequence-bootstrap-apply.puml). Archify is not installed: no `.archify.*` outputs. Known gap, does not block approval.
- Skills used: `factory-threat-modeling` (project `.claude/skills`, factory revision `a0b00b49b3438a60741c8563c424a0982c2e6a67` per `.factory.json`) for section 8. No Terraform or CI skill exists in the catalog, so none was reused.
- Design only. No credential, apply, IAM change, workflow or Terraform code is part of this phase.

## 1. Scope

In: a one-time, manually dispatched workflow that plans and applies `infra/bootstrap` for an environment that already has bootstrap state, in two stages (`identity-add`, `identity-prune`), so the Workload Identity provider condition and members move from the slug to the numeric repository and owner IDs (README migration, ADR-011). Also applies the pending bootstrap changes already in `infra/bootstrap` (deployer `roles/cloudtasks.queueAdmin`, planner custom role `cloudtasks.queues.getIamPolicy`) because they ship in the same plan.

Out: first bootstrap of a project with no state (prod today, see section 10), changing `infra/app`, the budget values, and any implementation code.

## 2. Resources

### 2.1 Terraform (implementation issues, listed here as the contract)

Existing resources in `infra/bootstrap` stay as they are. Changes:

| Resource or file | Change |
| --- | --- |
| `infra/bootstrap/backend.tf` | `terraform { backend "gcs" {} }` (partial). The workflow passes `-backend-config="bucket=<project>-tfstate" -backend-config="prefix=bootstrap"`. Local use after the cutover uses the same flags. |
| `google_storage_bucket.state` | Add `lifecycle { prevent_destroy = true }`. Add a lifecycle rule deleting objects with prefix `bootstrap-plans/` after 1 day (`matches_prefix`, `age = 1`). |
| `.terraform.lock.hcl` | Committed for `infra/bootstrap` so provider versions are reproducible in the workflow. |
| `infra/bootstrap/guard/` | Stage definitions and the role allowlist used by the guard (section 4.4), plus a script and tests. |

No new Terraform resource creates or manages `bootstrap-runner`, its key or its roles. They are created by the owner outside Terraform so that no plan can modify or revoke the credential that is applying it (a self-revoking apply would stop midway) and so the credential is not in state.

### 2.2 GCP, owner created, per environment

| Item | Definition |
| --- | --- |
| Service account | `bootstrap-runner@<project>.iam.gserviceaccount.com`, display name "Bootstrap apply (temporary)". Used only by this workflow. |
| Project roles | `roles/serviceusage.serviceUsageAdmin` (enable APIs, user project override), `roles/storage.admin` (state bucket, its IAM and objects), `roles/iam.workloadIdentityPoolAdmin` (pool, provider), `roles/iam.serviceAccountAdmin` (service accounts and their IAM policy), `roles/iam.roleAdmin` (custom role `archivistPlannerExtra`), `roles/resourcemanager.projectIamAdmin` (project IAM members, project read). |
| Billing account role | `roles/billing.costsManager` on the billing account, for `google_billing_budget` only. Removed at decommission. |
| Not granted | `roles/owner`, `roles/editor`, any Run, Firestore, Secret Manager, Artifact Registry or Cloud Tasks role, Organization or folder roles, `roles/iam.serviceAccountTokenCreator` or key admin on other accounts. |

The role set is the smallest that lets the current `infra/bootstrap` plan and apply. `projectIamAdmin` can grant any role, so the credential is effectively a project administrator for its lifetime; the controls are the lifetime, the gate and the guard, not the role list. The exact set is confirmed by the first real plan (section 6); a missing permission fails the plan and the owner adds only the named role, recorded on the issue.

### 2.3 GitHub (owner created; the owner may use `gh api` with their own login)

| Item | Definition |
| --- | --- |
| Environments | `bootstrap-dev` and `bootstrap-prod`. Required reviewer: `issacamara`. Prevent self-review: off (the owner is the sole reviewer and the dispatcher; the two approvals are the control). Deployment branches: custom policy, only `development`. Administrators may not bypass: on. |
| Environment secrets | `BOOTSTRAP_SA_KEY` (JSON key of `bootstrap-runner`), `BOOTSTRAP_BILLING_ACCOUNT_ID`. Never repository-level secrets, so no other workflow can read them. |
| Environment variables (not secret) | `BOOTSTRAP_PROJECT_ID`, `BOOTSTRAP_BUDGET_CURRENCY` (default EUR). Repository and owner IDs come from the `github.repository_id` and `github.repository_owner_id` contexts, not from stored values. |
| Existing environments `dev`, `prod` | Unchanged. They hold the deploy variables. The workflow does not use them; the verify workflow does. |
| Repository settings | Actions workflow permission default read-only; "Require approval for all outside collaborators" on; a CODEOWNERS entry for `.github/workflows/bootstrap-apply.yml`, `infra/bootstrap/**` naming `issacamara` (advisory on the current plan, see threat BT3). |

Agents never create, read or handle these secrets, the key or the billing account value.

## 3. Credential

| Aspect | Decision |
| --- | --- |
| Type | Service account JSON key of the dedicated `bootstrap-runner`. A key is chosen over an impersonated 1 hour token because it survives the two approvals; it is made short-lived by process, not by Google. |
| Who creates | The owner, in the Cloud Console or `gcloud`, only after the implementation is merged and approved and immediately before dispatching. One key per environment and per cutover. |
| Where it lives | Environment secret `BOOTSTRAP_SA_KEY` of `bootstrap-<env>` only. Never in the repository, a PR, chat, an issue or an artifact. Visible to no agent. |
| Lifetime | Target at most 24 hours between key creation and deletion; the SA and billing role are removed at the end of the last stage. If the organization policy allows, set a key expiry; the project has no organization, so rely on the process and a calendar reminder recorded on issue #126. |
| Rotation | None. Keys are not rotated; they are replaced by a new key if a stage is retried after a day, and the older key is deleted first. |
| Deletion | After the last stage and its verification: (1) delete the key in GCP, (2) delete the GitHub environment secrets, (3) remove the billing role, (4) delete the service account, (5) record the deletion times on issue #126, (6) optionally delete the environment and the workflow in a cleanup PR (the workflow without a secret fails closed). |
| Leak response | Suspected exposure at any time: (1) disable the service account (`gcloud iam service-accounts disable`), (2) delete the key, (3) delete the environment secret, (4) cancel running runs, (5) read Cloud Audit Logs admin activity for the principal and compare project IAM, provider and bucket IAM with the last reviewed plan, (6) revert anything unexpected through a reviewed plan or the owner console, (7) record on issue #126 and create a new key only after cause is understood. GitHub masks the secret in logs; the auth action writes the key file only into the runner temp directory of an ephemeral runner. |

## 4. Workflow design (contract for implementation)

### 4.1 Trigger and gating

- `on: workflow_dispatch` only, inputs `environment` (choice dev, prod) and `stage` (choice identity-add, identity-prune). No `pull_request`, `pull_request_target`, `push`, `schedule` or `workflow_run`.
- Top-level `permissions: {}`; jobs add only what they need. Plan and apply jobs: `contents: read`. Neither needs `id-token` (no OIDC: the key is the credential) and neither needs write access to GitHub.
- First step of each job fails unless `github.ref == 'refs/heads/development'` and the actor is `issacamara`; the environment deployment branch rule enforces the ref a second time.
- `concurrency: group bootstrap-<environment>`, `cancel-in-progress: false`, so one run per environment and no overlap on state.
- All actions are pinned to full commit SHAs with a version comment (checkout, `google-github-actions/auth`, `hashicorp/setup-terraform` with a pinned Terraform version and `terraform_wrapper: false`). `actions/checkout` uses `persist-credentials: false`. Terraform is run directly, no third-party action sees the key except `auth`.
- `timeout-minutes` set on every job. `terraform` runs with `-input=false -no-color`.

### 4.2 Plan job (`environment: bootstrap-<env>`, approval 1)

1. Resolve inputs to variables: `-var=environment`, `project_id`, `github_repository_id=${{ github.repository_id }}`, `github_repository_owner_id=${{ github.repository_owner_id }}`, `billing_account_id` from the secret, `retain_legacy_github_bindings` true for `identity-add`, false for `identity-prune`. Inputs reach `run` steps only through `env:`, never interpolated into scripts.
2. Authenticate with `google-github-actions/auth` using `credentials_json`, `create_credentials_file: true` in the runner temp directory.
3. Check that `gs://<project>-tfstate/bootstrap/default.tfstate` exists; otherwise fail with a message to upload the state (section 5). `terraform init` with the backend flags and the committed lock file (`-lockfile=readonly`).
4. `terraform plan -out=plan.tfplan -lock-timeout=60s`, then `terraform show -json plan.tfplan` into the guard.
5. Guard (4.4). On failure the job fails and stores nothing.
6. Store the plan at `gs://<project>-tfstate/bootstrap-plans/<run_id>-<run_attempt>.tfplan` and print its SHA-256 as a job output and in the summary. Never upload a GitHub artifact.
7. Job summary (public, so redacted): commit SHA, workflow file hash, stage, counts, a table of resource address and action, IAM members added and removed (service account and role names only, project IDs allowed, billing account and key material masked), provider before and after attribute condition and mappings, and the plan SHA-256.

### 4.3 Apply job (`needs: plan`, same environment, approval 2)

1. Same ref and actor checks, same auth, init and lock file.
2. Download the stored plan and fail unless its SHA-256 equals `needs.plan.outputs.plan_sha256` and the run SHA equals the plan job SHA.
3. Re-run the guard on `terraform show -json` of the saved plan (defense in depth).
4. `terraform apply -input=false plan.tfplan`. No `-auto-approve`, no re-plan. Terraform itself rejects the plan if the state changed since planning (serial or lineage).
5. After a successful apply: delete the stored plan; run `terraform plan -detailed-exitcode` with the same variables and require exit 0 (no drift); write the result and the new provider condition to the summary.
6. On failure: keep the stored plan for diagnosis until the bucket rule removes it (1 day), and write the state of the lock and the failing resource to the summary.

### 4.4 Stage guard

The guard reads the JSON plan and fails when any of these hold. The expected sets are committed under `infra/bootstrap/guard/` and reviewed in the implementation PR.

- State sanity: the plan creates `google_storage_bucket.state`, `google_iam_workload_identity_pool.github`, the provider or either service account (this means the state is empty or wrong).
- Protected addresses never deleted or replaced in either stage: state bucket, pool, provider, both service accounts, budget, custom role, `google_project_service.apis`.
- Stage `identity-add`: no delete actions at all. Allowed changes: update of the provider (condition and mappings), create of the two `*_by_id` members, create of missing `google_project_iam_member.deployer[...]` and `planner*` bindings, update of the custom role, `moved` renames.
- Stage `identity-prune`: the only deletes allowed are `google_service_account_iam_member.deployer_wif[0]` and `planner_wif[0]`, and the only provider update is removal of the two legacy attribute mappings.
- Role allowlist: every created or updated `*_iam_member` role must be in `guard/allowed-roles.txt` (the deployer roles, `roles/viewer`, `roles/iam.workloadIdentityUser`, `roles/storage.objectAdmin`, `roles/storage.objectViewer`, the custom role). Any other role, notably `owner`, `editor` or `iam.serviceAccountTokenCreator`, fails.
- Member allowlist: only the deployer, planner and the two principal sets for this repository ID.
- Any change to the budget amount or filter, region or bucket location fails (needs an owner decision outside this workflow).

The guard is a script with tests in the repository (no inline shell logic in the YAML).

## 5. State and locking

- Backend: GCS, bucket `<project>-tfstate`, prefix `bootstrap` (the SAD already reserves this prefix; `app` is separate). The bucket is versioned, private, uniform access, public access prevention enforced, noncurrent versions kept 30 days. Locking is Terraform's native GCS lock object; the workflow concurrency group prevents parallel runs.
- Today the bootstrap state is a local file on the owner's machine (README), and ADR-011 requires inventorying "exact Terraform bootstrap state location". Chicken-and-egg: the bucket is created by the same configuration that stores its state in it. Resolution for environments that already have state (dev): the bucket exists, the owner uploads the local `terraform.tfstate` once, as an object, to `gs://<project>-tfstate/bootstrap/default.tfstate` with `gcloud storage cp` or the console. This is not a Terraform command. The workflow's state check fails closed if the object is absent, and the guard fails if the plan wants to create the bucket, pool or provider, so a wrong or empty state can never produce a plan that is applied. If the local state is lost, stop and decide a recovery by `import` blocks in a new reviewed ADR amendment; the workflow does not improvise.
- Access to bootstrap state: `bootstrap-runner` (storage.admin), owner, deployer (objectAdmin on the bucket today; the implementation should narrow it to the `app/` prefix with an IAM condition), planner (objectViewer today; same narrowing). Bootstrap state holds no secret values (project number, billing account ID, IAM members); the app state (T12) is a separate object.
- Destroy guard: `prevent_destroy` on the bucket and the guard's protected addresses. Recovery of a corrupted or wrong state: restore a previous object generation (versioning) by `gcloud storage cp` of the chosen generation, owner action, then re-plan.
- Break-glass lock release: if a run died holding the lock, confirm no run is active, then the owner deletes the lock object `gs://<project>-tfstate/bootstrap/default.tflock` and records it on issue #126.
- Plans: stored at `bootstrap-plans/` (private, 1 day lifecycle), SHA-256 bound, deleted after apply. A saved plan contains the billing account ID and project data; it is never an artifact or log.

## 6. Verification

Run after each stage, and before the first stage as a baseline. Evidence goes on issue #126.

| Check | Pass condition |
| --- | --- |
| Plan review | Summary matches the stage's expected changes in the README migration; the plan SHA-256 in the summary equals the one checked by apply. |
| Post-apply drift | `terraform plan -detailed-exitcode` exits 0 in the apply job. |
| Provider state | Live provider shows the numeric-ID condition and, after `identity-prune`, no slug mappings; `gcloud iam workload-identity-pools providers describe` output recorded (non-secret fields). |
| Verify deployer identity | Dispatch the existing workflow with `dev` on `development` after each stage; require an executed, successful auth job (not skipped). |
| Deploy dev auth | A `Deploy dev` run reaches a green `google-github-actions/auth` step (the failing step today). |
| Planner path | A same-repository PR touching `infra/**` gets a successful `plan-dev` (not skipped), using the planner binding. |
| queueAdmin sufficiency | After `identity-add` the plan or live IAM shows the deployer holds `roles/cloudtasks.queueAdmin`; a real dev `Deploy dev` plan and apply of `infra/app` creates and reads the Cloud Tasks queue and its IAM without a permission error, and the drift check exits 0. If a permission is missing, the failing permission is named and handled as a change request, not by widening roles here. |
| Negative checks | A token from another repository, owner or the wrong deploy branch is rejected by the provider or binding (as ADR-011 step 3). |
| Decommission | Key, secrets, billing role and SA deleted; times recorded. |

## 7. Failure handling and rollback

| Situation | Handling |
| --- | --- |
| Guard rejects the plan | Nothing stored or applied. Fix configuration through a PR; re-dispatch. |
| Plan differs from what was reviewed (hash mismatch, run SHA mismatch, Terraform stale plan) | Apply fails before any change. Never apply a replan automatically; the owner re-dispatches the plan job and reviews again. |
| Apply fails or is cancelled midway | Terraform has written completed resources to state with the lock. Do not retry the apply job blindly. Release the lock only if no run is active, dispatch a new plan job for the same stage, review the remaining delta, apply. The stages are additive then subtractive, so a half-applied `identity-add` leaves legacy access intact (members retained) and a half-applied `identity-prune` is completed by planning again. |
| Auth or IAM propagation delay | Wait and re-run the verification; do not prune until `identity-add` is verified. |
| Authentication worse after a stage | Pause. The previous provider attributes and mappings are in the plan summary (before values) and in the state object versions. Restore by a reviewed revert PR on `development` and a new dispatch of the same stage inputs; the guard allows the provider update. Because the repository is already renamed, restoring the slug-based condition cannot authenticate the current repository; the practical rollback of `identity-prune` is to re-run `identity-add` (re-adds legacy mappings and members), and of `identity-add` is a forward fix of the ID-based condition. The state object version from before the run is kept for 30 days. |
| State corrupted or wrong | Restore the previous generation (section 5), then re-plan. |
| Key lost, leaked or expired | Leak response in section 3; create a new key, replace the secret, re-dispatch. |

## 8. Threat model

Scope: the dispatch to apply path for a workflow that holds a project-administering credential. Assets: project IAM and Workload Identity trust, state, the key, billing account ID, availability of deploys. Trust boundaries: owner, GitHub (repository, Actions, environments), GCP project, public internet readers of a public repository. Unknowns: whether the repository will later enable rulesets (the plan is currently advisory per ADR-005; branch protection availability was not verified in this phase).

Impact and likelihood are qualitative (High, Medium, Low) for a single-owner project.

| ID | Scenario (capability, entry, boundary, impact) | Imp. | Lik. | Mitigations and verification | Residual |
| --- | --- | --- | --- | --- | --- |
| BT1 | Key exposure: a step, log or artifact prints the key or the file persists | High | Low | Environment-scoped secret, only `auth` reads it, no artifacts, masked logs, ephemeral runner, `persist-credentials: false`, review of the workflow in the implementation PR; verify by grep of run logs after the first run; leak response section 3 | Short window of exposure at GitHub |
| BT2 | Malicious or accidental workflow edit merged to `development` uses the secret (for example to grant itself IAM) | High | Low | Secret only exists during the window; environment requires approval 1 before any job runs; the approver compares the run commit and workflow file hash in the summary against the approved implementation PR head; the owner approves every merge with `check_gate.py`; CODEOWNERS entry; guard runs from committed files | Approver error; advisory-only gates on the current plan |
| BT3 | Approval bypass: another actor dispatches, or an admin bypasses the environment | High | Low | Required reviewer, administrators cannot bypass, actor check, branch rule `development`, single reviewer is the owner (self-review allowed, the two prompts are the control); verify by a dispatch from another branch failing and by reading the environment settings | The owner can approve their own run by design |
| BT4 | Plan swap between review and apply | High | Low | SHA-256 binding, run SHA binding, Terraform stale-plan check, plan stored privately, guard rerun | None material |
| BT5 | Plan or summary leaks the billing account or sensitive IAM data in a public repository | Medium | Medium | Plan not an artifact, billing ID from secret and masked, summary lists names only, no raw plan in logs; verified by reading the first run summary | Project IDs and SA emails are public already |
| BT6 | The apply grants a dangerous role (owner, token creator) or removes trust incorrectly, via config drift in a legitimate PR | High | Low | Role and member allowlist and protected addresses in the guard, human plan review, stage-specific delete sets | Allowlist maintenance |
| BT7 | Dependency or action compromise (action, provider, Terraform binary) | High | Low | Pinned SHAs and provider lock file, pinned Terraform version, no marketplace action other than `auth` and `setup-terraform` touches the key, review on bump | Upstream compromise at pin time |
| BT8 | Script injection through inputs or branch or commit names | High | Low | Choice inputs only, `env:` indirection, no `${{ }}` in `run`, actionlint in `repository-checks` | None material |
| BT9 | Fork or outside collaborator triggers a run to read secrets | High | Low | `workflow_dispatch` only, environment secrets, deployment branch rule, no `pull_request_target`; fork PRs cannot reach environment secrets | None |
| BT10 | Concurrent runs or stale lock corrupt state or leave IAM half changed | Medium | Low | Concurrency group, GCS lock, versioned state, apply from saved plan, failure handling section 7 | Manual lock release |
| BT11 | Standing exposure: the key or workflow forgotten after the cutover | High | Medium | Decommission checklist on the issue, calendar reminder, key age target 24 hours, optional workflow removal PR; verify that the secret list and service account are gone | Depends on the owner |
| BT12 | State bucket removed or emptied by the apply | High | Low | `prevent_destroy`, protected addresses, versioning, backup copy of the original local state kept by the owner | None material |

Open threat decisions for the owner are in section 10.

## 9. Test strategy and acceptance

| Criterion | Evidence |
| --- | --- |
| AC-1 ADR, design, visual, Terraform and GitHub resources | This PR: ADR-012, this document, the `.puml`. Visual output gap recorded above. |
| AC-2 Owner approval | Decision comment by `issacamara` naming the full 40 character head SHA of the architecture PR; `check_gate.py` confirms. |
| Implementation (later issues) | Unit tests of the guard script with fixture plan JSON (expected, forbidden delete, forbidden role, empty state); `terraform fmt`, `validate`, `tflint`, `trivy config`; `terraform test` for `infra/bootstrap`; actionlint of the new workflow; a test that the workflow has only `workflow_dispatch`, `permissions: {}` at top, SHA-pinned actions and no `${{ }}` in `run`; dry run of the plan job with a throwaway project is not required, the first real plan is the integration test and is approved by the owner. |

## 10. Open questions for the owner

1. First bootstrap of a project with no state (prod today): this design does not cover it, because the state bucket does not exist yet. Recommendation: when prod is needed, run a separate decision: the owner pre-creates the state bucket with the same settings and a follow-up stage adds an `import` block for it, or prod bootstrap stays a documented local owner step. Which do you prefer, and is prod needed now?
2. Environment self-review: the plan assumes "prevent self-review" is off so the sole reviewer can approve. Confirm.
3. Key versus token: confirm a JSON key for `bootstrap-runner` with the process-based 24 hour lifetime, rather than a 1 hour impersonated token re-minted per job.
4. Local state: confirm the file for dev still exists on your machine (README says local) and that you will upload it as an object. If it is lost the workflow cannot run.
5. Whether to remove the workflow after the cutover (recommended) or keep it inert.

## 11. Suggested implementation breakdown (for Orchestration)

1. Terraform: `backend.tf`, `prevent_destroy`, plan lifecycle rule, lock file, state prefix narrowing for deployer and planner, README local-use update.
2. Guard script, stage and role files, and tests.
3. Workflow `bootstrap-apply.yml`, CODEOWNERS entry, workflow tests.
4. Owner runbook: GitHub environment and GCP setup steps, state upload, dispatch, verify, decommission (README and runbook). Docs and SAD alignment.

The cutover itself (dispatches) is an owner-approved operation after those issues merge and the verification issue records its evidence.
