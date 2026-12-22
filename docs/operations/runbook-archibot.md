# Runbook: Archibot operations

- Artifact ID: RUNBOOK-archibot (version recorded by PR head SHA; this file carries no approval status)
- Issue: #23 (epic #5). Requirements: BR-012, BR-014, AC-015.
- Design sources: [SAD](../architecture/sad-archibot.md) (Deployment and operations, Terraform for cloud, Data lifecycle), [ADR-004](../architecture/adr/ADR-004-access-by-iap.md), [ADR-005](../architecture/adr/ADR-005-terraform-projects-state-and-identity.md), [ADR-006](../architecture/adr/ADR-006-digest-promotion-verify-before-traffic.md), [ADR-007](../architecture/adr/ADR-007-free-gemini-api-primary-and-fallback.md), [operating guide](../operating-guide.md).

This runbook contains no secrets, e-mail addresses or account IDs. Write real values only into your shell and into the git-ignored `env/*.tfvars` files. A step marked **(live run #24)** has not been exercised against real GCP yet; issue #24 verifies it on dev. Prod details that belong to `deploy-prod.yml` (issue #22) are marked "see deploy-prod.yml (issue #22)".

## 0. Conventions

Pick the environment once per shell session. `dev` uses project `dev-archibot`, `prod` uses `prod-archibot` (the Terraform defaults in `env/*.tfvars.example`; use your real IDs if those were taken).

```sh
export ENV=dev                       # or prod
export P=dev-archibot               # or prod-archibot
export REGION=europe-west1
export SERVICE=archivist            # Cloud Run service (infra/app local.service_name)
export JOB=archivist-ingest          # Cloud Run job (infra/app local.job_name)
export REPO_ROOT="$(git rev-parse --show-toplevel)"   # run this line inside your clone of the repository
export GH_REPO=issacamara/archibot  # lets `gh` work from any directory (section 3 runs outside the clone)
export BUCKET="$P-corpus"            # corpus bucket (infra/app google_storage_bucket.corpus)
export REPO="$REGION-docker.pkg.dev/$P/archivist/archivist"   # image repository (deploy-dev.yml)
```

Every `cd infra/...` below means `cd "$REPO_ROOT/infra/..."`; start from the repository root if you open a new shell.

Run `gcloud auth login` and `gcloud auth application-default login` with the owner account. Needed tools: `gcloud`, `terraform` (>= 1.6), `gh`, `curl`, `jq`.

## 1. Owner prerequisites (in this order)

Agents never perform these (SAD, Prerequisites the owner performs).

1. **GCP projects and billing.** Create `dev-archibot` and `prod-archibot` (or available IDs) and link a billing account to each. Find the billing account ID with `gcloud billing accounts list`. The budget currency (default `EUR`) must equal the billing account currency, or the budget is refused. Your account needs to administer the projects and the billing account.
2. **Enable the APIs bootstrap itself depends on** (safe to repeat; bootstrap enables the full list afterwards):
   ```sh
   gcloud services enable cloudresourcemanager.googleapis.com serviceusage.googleapis.com \
     cloudbilling.googleapis.com billingbudgets.googleapis.com --project "$P"
   ```
3. **Gemini API key.** In Google AI Studio create a separate project **without billing** and an API key; restrict the key to the Generative Language API (SAD, Credentials; calls through a billed project would count as a Paid Service). Keep it in your clipboard or password manager only.
4. **Roles for the OAuth client.** In each project your account needs `roles/iap.settingsAdmin` and `roles/oauthconfig.editor` (project Owner is enough in a no-organisation personal project; see ADR-004).
5. **OAuth consent screen and IAP OAuth client, once per project** (console; Terraform cannot create them without an organisation):
   - Google Auth Platform (older name: APIs and Services, OAuth consent screen): user type **External**; add the owner Google account as test user (or publish the app).
   - Create an OAuth client of type **Web application** ("Auto generate credentials" is acceptable per the SAD). For a custom IAP client the authorized redirect URI is `https://iap.googleapis.com/v1/oauth/clientIds/<CLIENT_ID>:handleRedirect` (edit the client after creation, when the ID is known). **(live run #24)** Confirm this redirect step against the console at first use.
   - Note the client ID (`<id>.apps.googleusercontent.com`, public) and keep the client secret for step 3 of section 3.
6. **A2 statement.** The owner's personal-use statement (BRD log row A2, BR-012, AC-015) must be on record before the real PDF is uploaded. It is in `docs/requirements/brd-archibot.md` row A2; section 5 repeats it as a gate.
7. **The PDF and its edition.** Have the owner's PDF and the exact edition and printing text ready (BR-014), for example `DAMA-DMBOK2 2nd ed 2017 printing`. Avoid commas in the text; if it needs one, use the escape in section 5.

## 2. Bootstrap, once per environment (`infra/bootstrap`)

Source: `infra/bootstrap/main.tf`, `README.md` (Bootstrap infrastructure). The first apply keeps state locally, so use **one copy of the directory per environment**:

```sh
cp -R "$REPO_ROOT/infra/bootstrap" "$HOME/archibot-bootstrap-$ENV"
cd "$HOME/archibot-bootstrap-$ENV"
cp env/$ENV.tfvars.example env/$ENV.tfvars     # edit billing_account_id; keep this file out of Git
terraform init
terraform plan  -var-file=env/$ENV.tfvars
terraform apply -var-file=env/$ENV.tfvars
terraform output
```

`terraform output` prints `workload_identity_provider`, `deployer_service_account_email`, `planner_service_account_email` and `state_bucket` (`<project>-tfstate`). Expected resources: state bucket, Workload Identity pool and GitHub provider restricted to Archibot's repository and owner IDs, `deployer` (federates only from `refs/heads/development` for `dev`, `refs/heads/main` for `prod`) and `planner` service accounts, the custom role `archivistPlannerExtra`, the APIs, and the monthly budget (5 EUR, alerts at 50, 90, 100 percent actual and 100 percent forecast, sent to billing admins).

**If you applied bootstrap before `archivistPlannerExtra` existed**, re-apply it for each environment (`terraform apply -var-file=env/$ENV.tfvars`); until then the plan job fails at refresh with permission errors.

**Move bootstrap state into its bucket** (optional but recommended for a first bootstrap, so the state is versioned). **Warning: never do this, and never run Terraform in this directory with the old local state, for an environment that has been through the section 2.1 cutover (dev).** After that cutover the remote object `gs://<project>-tfstate/bootstrap/default.tfstate` is the source of truth, the local `terraform.tfstate` and any local backend config are stale, and `terraform init -migrate-state` with them can overwrite the newer remote state. The local path stays valid only for a first bootstrap of an environment with no remote state yet, such as prod:

```sh
cat > backend_override.tf <<EOF
terraform {
  backend "gcs" {
    bucket = "$P-tfstate"
    prefix = "bootstrap"
  }
}
EOF
terraform init -migrate-state      # answer yes
```

Repeat section 2 (not 2.1, which is the dev-only cutover; prod bootstrap stays a manual owner step) and sections 3 and 4 for `prod` when you promote (section 9); the dev apply of `infra/app` needs prod bootstrap first only if you set `prod_deployer_email`.

### 2.1 Dev identity cutover through the Bootstrap apply workflow (`bootstrap-dev`)

Issue #137, epic #128. Sources: [ADR-012 bootstrap-apply-from-github-actions](../architecture/adr/ADR-012-bootstrap-apply-from-github-actions.md) (not the evaluation ADR-012 cited in 10.8), [bootstrap-apply-design.md](../architecture/bootstrap-apply-design.md) (sections 2.2 to 3, 5, 6 and 7, referred to below as "design"), [ADR-011](../architecture/adr/ADR-011-archibot-identity.md), [ADR-013 bootstrap-apply-registration-stub-on-main](../architecture/adr/ADR-013-bootstrap-apply-registration-stub-on-main.md) (amends the bootstrap ADR-012) with section 12 of [bootstrap-apply-design.md](../architecture/bootstrap-apply-design.md), `.github/workflows/bootstrap-apply.yml`. The `bootstrap-apply.yml` on `development` is the workflow that runs; GitHub only registers a dispatchable workflow from the default branch, so the copy on `main` is an inert registration stub (same name, trigger and inputs) that only fails and is never the run you want.

This section moves the **dev** Workload Identity provider from the slug-based condition to the numeric repository and owner IDs. You do it with the manually dispatched, approval-gated workflow **Bootstrap apply** (`bootstrap-apply.yml`), not with local Terraform. The local steps of section 2 stay valid for a first bootstrap and are the documented fallback (ADR-005); do not run Terraform locally as part of this cutover. **From the state upload (precondition 7) on, the remote object `gs://<project>-tfstate/bootstrap/default.tfstate` is the source of truth: the local state file (kept only as a backup) and any local backend config are stale and must never be migrated, re-uploaded or used with Terraform, because that could overwrite the newer remote state.** Prod is out of scope (design D1). Every command is for your own login (`gcloud auth login`, `gh auth login`). No agent creates or reads the key, the secrets or the billing account ID. The document uses `<PLACEHOLDERS>` only; never write a real key, billing account ID or secret into Git, an issue, a PR, a chat or a shell history you share.

Shell variables for this section (extends section 0; run it in a shell with `ENV=dev`):

```sh
export P=dev-archibot                              # must equal project_id in infra/bootstrap/workflow/dev.vars.json
export GH_REPO=issacamara/archibot
export STATE_BUCKET="$P-tfstate"
export RUNNER="bootstrap-runner@$P.iam.gserviceaccount.com"
export RECORDED_SHA=<40-hex implementation merge commit recorded on issue #126>
read -r -s BILLING_ACCOUNT_ID && export BILLING_ACCOUNT_ID   # type the ID, nothing is echoed; never paste it anywhere else
```

#### 2.1.1 Owner preconditions, in this order

Complete each item and verify it before the next. The key (item 9) is created last.

1. **Ruleset on `development`**: require a pull request, block force pushes and deletion, require the repository's required status checks, no bypass actors. Required approvals stay 0 because the sole author cannot approve their own PR (design 2.4 item 1). Create it in Settings, Rules, Rulesets. Verify (read only):
   ```sh
   gh api "repos/$GH_REPO/rulesets" --jq '.[] | {id, name, target, enforcement}'
   gh api "repos/$GH_REPO/rulesets/<RULESET_ID>" --jq '{conditions, bypass_actors, rules: [.rules[].type]}'
   ```
   Expect `enforcement: active`, the `refs/heads/development` ref, `bypass_actors: []` and the rule types `pull_request`, `non_fast_forward`, `deletion` and `required_status_checks`.
2. **CODEOWNERS present** with entries for `.github/workflows/**`, `infra/**`, `scripts/**` and `docs/architecture/adr/**` naming `issacamara`:
   ```sh
   gh api "repos/$GH_REPO/contents/.github/CODEOWNERS?ref=$RECORDED_SHA" --jq '.content' | base64 -d
   ```
3. **`development` frozen at the recorded SHA.** Record the implementation merge commit on issue #126 (the 40-character SHA of the `development` tip that contains the guard, the workflow, CODEOWNERS and this runbook). From now until decommission step 8, merge nothing else into `development` and do not relax the ruleset. A change needed during the cutover is a new implementation merge, a new recorded SHA and a restart from item 1. The registration stub (item 6a) is a change to `main`, not to `development`, so it does not move the freeze SHA; the main-to-development sync (design 12.9) must be completed before the SHA is recorded or after decommission, never during the freeze. Check before every dispatch and every approval:
   ```sh
   [ "$(gh api "repos/$GH_REPO/commits/development" --jq .sha)" = "$RECORDED_SHA" ] && echo "development is at the recorded SHA" || echo "STOP: development moved"
   ```
4. **Environment `bootstrap-dev`**: required reviewer `issacamara`, prevent self-review **off** (accepted risk D2: the two approval prompts and your SHA comparison are the control), administrators may not bypass, deployment branches restricted to `development`. Create it in Settings, Environments, or:
   ```sh
   OWNER_USER_ID=$(gh api users/issacamara --jq .id)
   gh api -X PUT "repos/$GH_REPO/environments/bootstrap-dev" --input - <<EOF
   {"prevent_self_review": false, "can_admins_bypass": false,
    "reviewers": [{"type": "User", "id": $OWNER_USER_ID}],
    "deployment_branch_policy": {"protected_branches": false, "custom_branch_policies": true}}
   EOF
   gh api -X POST "repos/$GH_REPO/environments/bootstrap-dev/deployment-branch-policies" -f name=development -f type=branch
   gh api "repos/$GH_REPO/environments/bootstrap-dev" --jq '{can_admins_bypass, protection_rules, deployment_branch_policy}'
   gh api "repos/$GH_REPO/environments/bootstrap-dev/deployment-branch-policies" --jq '.branch_policies[] | {name, type}'
   ```
   Expect one reviewer (`issacamara`), `prevent_self_review: false`, `can_admins_bypass: false` and exactly one branch policy `development`. Create no secret and no variable yet.
5. **Default Actions token read-only** (repository setting):
   ```sh
   gh api -X PUT "repos/$GH_REPO/actions/permissions/workflow" -f default_workflow_permissions=read
   gh api "repos/$GH_REPO/actions/permissions/workflow" --jq .default_workflow_permissions   # read
   ```
6. **Runner service account, created disabled, with conditioned grants and the billing role** (design 2.2). It is disabled until just before a dispatch and disabled again after each stage:
   ```sh
   gcloud iam service-accounts create bootstrap-runner --project="$P" --display-name="Bootstrap apply (temporary)"
   gcloud iam service-accounts disable "$RUNNER" --project="$P"
   EXPIRY=$(date -u -d '+24 hours' +%Y-%m-%dT%H:%M:%SZ)      # macOS: date -u -v+24H +%Y-%m-%dT%H:%M:%SZ
   for ROLE in roles/serviceusage.serviceUsageAdmin roles/storage.admin roles/iam.workloadIdentityPoolAdmin \
               roles/iam.serviceAccountAdmin roles/iam.roleAdmin roles/resourcemanager.projectIamAdmin; do
     gcloud projects add-iam-policy-binding "$P" --member="serviceAccount:$RUNNER" --role="$ROLE" --quiet \
       --condition="expression=request.time < timestamp('$EXPIRY'),title=bootstrap-runner-expiry,description=Expires 24 hours after the stage start"
   done
   gcloud billing accounts add-iam-policy-binding "$BILLING_ACCOUNT_ID" --member="serviceAccount:$RUNNER" --role="roles/billing.costsManager"
   ```
   Do not grant `roles/owner`, `roles/editor`, any Run, Firestore, Secret Manager, Artifact Registry or Cloud Tasks role, or any organization or folder role. `roles/billing.costsManager` (budget only) may not support conditions; the disabled account and its removal at decommission are the control. **The 24-hour clock starts at the grant**, and a stage (key, dispatch, both approvals) must finish inside it. Run the `EXPIRY` and `for` block again at the start of every stage (2.1.3 step 1); an expired condition leaves a dead binding that decommission step 5 removes. Verify (read only):
   ```sh
   gcloud iam service-accounts describe "$RUNNER" --project="$P" --format="value(disabled)"      # True
   gcloud projects get-iam-policy "$P" --flatten="bindings[].members" --filter="bindings.members:serviceAccount:$RUNNER" \
     --format="table(bindings.role, bindings.condition.title, bindings.condition.expression)"   # six roles, each with the expiry condition
   ```
   If the first real plan fails for a missing permission, add only the named role and record it on issue #126.
6a. **Workflow registered on the default branch via the stub on `main`.** GitHub lists and dispatches a `workflow_dispatch` workflow only if its file exists on the default branch (`main`), so until the stub is there `gh workflow run`, `gh run list --workflow bootstrap-apply.yml` and every command of 2.1.3 return "not found" (404) for the `development` copy (ADR-013, design 12.1 and 12.7). This item comes before the state upload (item 7) and the key (item 9), so complete it first. Verify (read only):
   ```sh
   # registration: one entry, state active, path on main
   gh api "repos/$GH_REPO/actions/workflows" --jq '.workflows[] | select(.path==".github/workflows/bootstrap-apply.yml") | {id,name,state}'
   # the stub on main is the approved blob
   gh api "repos/$GH_REPO/contents/.github/workflows/bootstrap-apply.yml?ref=main" --jq .sha     # 9398e91b4a6224305e4cfc8fb9e031f90e08238b
   # T1 dry run (owner, harmless): a zero expected_commit stops at preflight, before any environment, secret or GCP call
   gh workflow run bootstrap-apply.yml --repo "$GH_REPO" --ref development -f stage=identity-add -f expected_commit=0000000000000000000000000000000000000000
   ```
   Expect exactly one entry with `state` `active`, the blob `9398e91b4a6224305e4cfc8fb9e031f90e08238b` (the commit the stub was delivered in is recorded on issue #126), and for the T1 run `headBranch` `development`, jobs `preflight` (red with `FAIL [run-identity] GITHUB_WORKFLOW_SHA, GITHUB_SHA and expected_commit must be identical`, because the zero `expected_commit` differs from the run's commit), `plan` and `apply` (skipped) and no `registration-stub` job. Record the T1 result on issue #126. If the stub is absent, disabled, has another blob, or T1 ran the stub or was rejected, **STOP: create no key**; nothing has been applied, and the owner decides the fallback of ADR-013 Decision 7 (F1 or F2). No key is created until this item passes.
7. **GATE: the local dev bootstrap state file must exist before the first dispatch.** Confirm the file from the original apply of section 2 (typically `$HOME/archibot-bootstrap-dev/terraform.tfstate`) and read it without Terraform:
   ```sh
   export STATE_FILE="$HOME/archibot-bootstrap-dev/terraform.tfstate"      # your actual path
   ls -l "$STATE_FILE" && jq '{version, serial, resources: (.resources | length)}' "$STATE_FILE"
   jq -r '.resources[] | "\(.type).\(.name)"' "$STATE_FILE" | sort      # expect the bucket, pool, provider, both service accounts, budget, role, APIs
   ```
   **If the file is lost or empty, STOP.** Do not create a key and do not dispatch. Recovery by `import` blocks is a separate reviewed decision (design section 5, and "Still open" item 2 in section 10 of `docs/architecture/bootstrap-apply-design.md`). Keep the local file as a backup; do not delete or edit it. Upload it once as an object (not a Terraform command), refusing to overwrite an existing remote state, and verify:
   ```sh
   gcloud storage ls "gs://$STATE_BUCKET/bootstrap/"                          # expect nothing yet; stop and investigate if default.tfstate exists
   gcloud storage cp --no-clobber "$STATE_FILE" "gs://$STATE_BUCKET/bootstrap/default.tfstate"
   gcloud storage hash --hex "$STATE_FILE" "gs://$STATE_BUCKET/bootstrap/default.tfstate"     # the md5 values must match
   ```
   The workflow also fails closed with "The bootstrap state object is absent" if the object is missing, and the guard fails if a plan wants to create the bucket, pool, provider or service accounts (an empty or wrong state).
8. **Confirm `infra/bootstrap/workflow/dev.vars.json`** against your own tfvars and live values, then record the confirmation on issue #126:
   ```sh
   git show "$RECORDED_SHA:infra/bootstrap/workflow/dev.vars.json"        # project_id, environment, region, budget_amount, budget_currency
   grep -E '^(project_id|environment|region|budget_amount|budget_currency)' "$HOME/archibot-bootstrap-dev/env/dev.tfvars"
   ```
   `project_id` must equal `$P`, which also fixes the state bucket (`<project_id>-tfstate`). A mismatch with live values shows as an unexpected update and fails the guard. Also decide and record the state bucket **soft delete** setting (design: not set by Terraform): check `gcloud storage buckets describe "gs://$STATE_BUCKET" --format="json(soft_delete_policy)"`. Soft-deleted copies of a stored plan (it holds the billing account ID, no credential) stay for the retention period and are readable by project `storage.admin` holders. Either accept the retention and record that, or ask for a reviewed Terraform change; do not change the bucket with `gcloud`, because the bucket is Terraform-managed and the post-apply drift check must exit 0.
9. **Only then, per stage: enable the service account, create the key and the two environment secrets** (2.1.3 step 2).

#### 2.1.2 What the workflow does (read before dispatching)

`bootstrap-apply.yml` has three jobs, all `development` and `issacamara` only, concurrency group `bootstrap-dev`:

| Job | Environment | What it does |
| --- | --- | --- |
| `preflight` | none, no secret | Fails unless `GITHUB_WORKFLOW_SHA`, `GITHUB_SHA` and the `expected_commit` input are identical 40-character values (a workflow file that is not the one at the approved commit, or another ref, fails here), then unless `HEAD` equals the `expected_commit` input; runs the static checks and the guard unit tests; prints the tree ID of `infra/bootstrap` and the blob ID of `bootstrap-apply.yml` as audit values. |
| `plan` | `bootstrap-dev` (approval 1) | Fails unless the state object exists, writes `backend_override.tf`, plans with `workflow/dev.vars.json`, runs the stage guard, stores the plan privately under `bootstrap-plans/` in the state bucket and prints the plan SHA-256 and creation time. |
| `apply` | `bootstrap-dev` (approval 2) | Fetches the plan; fails unless its SHA-256 equals the plan job output and it is at most 24 hours old; re-runs the guard; applies the saved plan; deletes every generation of the stored plan; requires a post-apply `terraform plan -detailed-exitcode` of 0. |

Inputs: `stage` (`identity-add` or `identity-prune`) and `expected_commit` (the 40-character SHA recorded on issue #126). **`preflight` lives in the workflow file a bad merge would edit, so it only stops accidental drift. The real control is you comparing the commit SHA on each approval prompt with the recorded SHA.** A run whose SHA differs is rejected, not approved.

#### 2.1.3 Stage procedure (run for `identity-add`, verify, then for `identity-prune`)

1. **Window start.** Check that `development` is still at the recorded SHA (item 3). Re-run the conditioned grants of item 6 so the 24-hour condition starts now. Confirm nothing is running or waiting:
   ```sh
   for S in in_progress queued waiting; do gh run list --repo "$GH_REPO" --workflow bootstrap-apply.yml --status "$S"; done
   ```
2. **Enable, key, secrets.** One key per stage; the key file exists only briefly and is never opened or printed:
   ```sh
   gcloud iam service-accounts enable "$RUNNER" --project="$P"
   KEY_DIR=$(mktemp -d); KEY_FILE="$KEY_DIR/key.json"
   (umask 077; gcloud iam service-accounts keys create "$KEY_FILE" --iam-account="$RUNNER" --project="$P")
   gh secret set BOOTSTRAP_SA_KEY --env bootstrap-dev --repo "$GH_REPO" < "$KEY_FILE"
   printf '%s' "$BILLING_ACCOUNT_ID" | gh secret set BOOTSTRAP_BILLING_ACCOUNT_ID --env bootstrap-dev --repo "$GH_REPO"
   shred -u "$KEY_FILE" 2>/dev/null || rm -f "$KEY_FILE"; rmdir "$KEY_DIR"
   gh secret list --env bootstrap-dev --repo "$GH_REPO"                       # names and dates only
   gcloud iam service-accounts keys list --iam-account="$RUNNER" --project="$P" --managed-by=user   # exactly one key
   ```
3. **Dispatch.** Set `STAGE` to the stage you are running now (`identity-add` first, `identity-prune` only after `identity-add` is verified). Record the newest existing run before dispatching, then wait for a new run, so the second stage never picks up the first stage's finished run:
   ```sh
   export STAGE=identity-add            # later: export STAGE=identity-prune
   PREV_ID=$(gh run list --repo "$GH_REPO" --workflow bootstrap-apply.yml --branch development --event workflow_dispatch --limit 1 --json databaseId --jq '.[0].databaseId // 0')
   gh workflow run bootstrap-apply.yml --repo "$GH_REPO" --ref development -f stage="$STAGE" -f expected_commit="$RECORDED_SHA"
   wait_new_run() {                      # up to 24 tries, 5 s apart (2 minutes)
     local id
     for _ in $(seq 24); do
       sleep 5
       id=$(gh run list --repo "$GH_REPO" --workflow bootstrap-apply.yml --branch development --event workflow_dispatch --limit 1 --json databaseId --jq '.[0].databaseId // 0')
       if [ "${id:-0}" -gt "$PREV_ID" ]; then echo "$id"; return 0; fi
     done
     echo "STOP: no new run appeared. Check that the dispatch succeeded, the ref and that the workflow is enabled. A 404 'workflow not found' at dispatch means the stub is not on main or is disabled (item 6a). Do not approve anything." >&2
     return 1
   }
   RUN_ID=$(wait_new_run) \
     && gh run view "$RUN_ID" --repo "$GH_REPO" --json databaseId,headBranch,headSha,createdAt,status,jobs --jq '{databaseId,headBranch,headSha,createdAt,status,jobs:[.jobs[].name]}' \
     && { [ "$(gh run view "$RUN_ID" --repo "$GH_REPO" --json headBranch --jq .headBranch)" = "development" ] \
          && [ "$(gh run view "$RUN_ID" --repo "$GH_REPO" --json jobs --jq '[.jobs[].name] | join(",")')" = "preflight,plan,apply" ] \
          && echo "run is the development copy (jobs preflight, plan, apply)" || { echo "STOP: not the development copy (registration stub?), do not approve"; false; }; } \
     && { [ "$(gh run view "$RUN_ID" --repo "$GH_REPO" --json headSha --jq .headSha)" = "$RECORDED_SHA" ] \
          && echo "run head equals the recorded SHA" || { echo "STOP: wrong head SHA, do not approve"; false; }; } \
     && gh run watch "$RUN_ID" --repo "$GH_REPO"
   ```
   Check that `createdAt` is just after your dispatch (residual race: if another dispatch happens in the same seconds the id test can pick it; `createdAt`, the head SHA check and the approval prompt are the guard). If any line prints STOP, do not continue. If the dispatch itself fails with "workflow not found" (404): the stub is not on `main` or is disabled; do not proceed (item 6a). Expected: `preflight` succeeds and prints `run identity: GITHUB_WORKFLOW_SHA, GITHUB_SHA and expected_commit equal <SHA>` and `commit: HEAD equals expected_commit`; then the run waits at `plan` for approval 1.
4. **Approval 1 (`plan`).** Before approving, compare the commit SHA shown on the "Review pending deployments" prompt, and the run's head SHA, with the recorded one, and compare the preflight audit values with GitHub:
   ```sh
   gh run view "$RUN_ID" --repo "$GH_REPO" --json headSha,headBranch,event --jq .   # headSha equals $RECORDED_SHA, branch development
   gh api "repos/$GH_REPO/git/trees/$RECORDED_SHA:infra/bootstrap" --jq .sha      # equals the preflight "audit tree" value
   gh api "repos/$GH_REPO/contents/.github/workflows/bootstrap-apply.yml?ref=$RECORDED_SHA" --jq .sha   # equals the "audit blob" value
   ```
   Reject (do not approve) on any difference. Approve in the run page.
5. **Plan review.** After the `plan` job, read its summary: the guard table must match the expected set of the stage and nothing else. `identity-add`: provider update (ID-based condition and the two ID mappings, legacy mappings retained), creation of `deployer_wif_by_id` and `planner_wif_by_id`, the `moved` renames of the legacy members, creation of the `google_project_iam_member.deployer` roles `cloudtasks.queueAdmin`, `logging.configWriter`, `monitoring.alertPolicyEditor` and `monitoring.notificationChannelEditor`, an update of `planner_extra` (only `cloudtasks.queues.getIamPolicy`, if live lacks it) and an update of the state bucket limited to the lifecycle rule; no delete. `identity-prune`: the only deletes are `deployer_wif[0]` and `planner_wif[0]`, and the only provider update removes `attribute.repository` and `attribute.repository_ref`. Note the plan SHA-256 and creation time. A guard rejection stores and applies nothing (2.1.4).
6. **Approval 2 (`apply`).** Within 24 hours of the plan, repeat the SHA comparison of step 4 on the second prompt (the apply job fails closed on a plan older than 24 hours; re-run the plan job). Approve.
7. **Result.** `apply` is green and its summary shows "Post-apply drift check passed (exit 0)." plus the guard table. Confirm the stored plan is gone (verification table, "Plan removal").
8. **Close the stage immediately**, whether it succeeded or failed (design 3, "Deletion", per stage):
   ```sh
   gcloud iam service-accounts disable "$RUNNER" --project="$P"
   gcloud iam service-accounts keys list --iam-account="$RUNNER" --project="$P" --managed-by=user --format="value(name)"
   gcloud iam service-accounts keys delete <KEY_ID> --iam-account="$RUNNER" --project="$P"      # KEY_ID is the last path segment of the listed name
   gh secret delete BOOTSTRAP_SA_KEY --env bootstrap-dev --repo "$GH_REPO"
   gcloud iam service-accounts keys list --iam-account="$RUNNER" --project="$P" --managed-by=user  # none
   ```
   `BOOTSTRAP_BILLING_ACCOUNT_ID` is not a credential and may stay until decommission step 2; the runner's conditioned grants expire by themselves. A retried or second stage gets a new key, new conditions (step 1) and a new secret.
9. **Verify** with the table in 2.1.5 and record the evidence on issue #126. Do not start `identity-prune` before `identity-add` is verified (allow IAM propagation time). **Before dispatching `identity-prune`:** after the repository rename the slug-based members and mappings can never match a token of `issacamara/archibot`, so re-running `identity-add` after a prune restores no working access; `identity-add` has no real rollback beyond a forward fix by a reviewed PR and a new dispatch. Prune only when the ID-based access is verified.

#### 2.1.4 Failure handling and rollback (design 7)

| Situation | Handling |
| --- | --- |
| Guard rejects the plan | Nothing is stored or applied. Fix through a PR (a new implementation SHA, so a new recorded SHA and a restart from precondition 3). Close the stage (step 8). |
| Plan differs from what was reviewed | Apply fails before any change (hash mismatch or Terraform stale plan). Re-run the plan job, review again. Never an automatic re-plan. |
| Apply fails or is cancelled midway | Terraform has written completed resources to state. **Do not retry the apply job.** Release the lock only if no run is active (below), dispatch a new plan job for the same stage, review the remaining delta, then apply. The stored plan stays for diagnosis (the lifecycle backstop removes it in about 2 days). |
| IAM propagation delay | Wait and re-verify; do not prune until `identity-add` is verified. |
| Authentication worse after a stage | Pause. After the repository rename the slug-based members and mappings can never match a token of `issacamara/archibot`, so re-running `identity-add` after a prune restores no working access. `identity-prune` removes only non-functional grants. `identity-add` has no real rollback beyond a forward fix of the ID-based condition and members by a reviewed PR and a new dispatch. The before values in the plan summary and the state object versions are diagnostic evidence only. |
| State corrupted or wrong | Restore an older object generation only as a last resort (owner action), then plan afresh and reconcile live IAM; restoring without reverting live IAM creates drift. |
| Key lost, leaked or expired | Leak response below; new key, replace the secret, re-dispatch. |
| A run died holding the lock | Confirm no run is active, then release the lock and record it on issue #126: |

```sh
for S in in_progress queued waiting; do gh run list --repo "$GH_REPO" --workflow bootstrap-apply.yml --status "$S"; done   # all empty
gcloud storage ls "gs://$STATE_BUCKET/bootstrap/default.tflock"
gcloud storage rm "gs://$STATE_BUCKET/bootstrap/default.tflock"
```

**Leak response** (key, secret or billing ID exposed, or a run that should not have happened). In this order, speed first:

1. Disable the service account: `gcloud iam service-accounts disable "$RUNNER" --project="$P"`.
2. Delete the key (list with `--managed-by=user`, delete with `keys delete`, as in 2.1.3 step 8).
3. Delete the environment secrets: `gh secret delete BOOTSTRAP_SA_KEY --env bootstrap-dev --repo "$GH_REPO"` and the same for `BOOTSTRAP_BILLING_ACCOUNT_ID`.
4. Cancel running runs: `gh run list --repo "$GH_REPO" --workflow bootstrap-apply.yml --status in_progress`, then `gh run cancel <RUN_ID> --repo "$GH_REPO"` for each (also `queued` and `waiting`).
5. Read Cloud Audit Logs admin activity for the principal and compare project IAM, the provider and the bucket IAM with the last reviewed plan:
   ```sh
   gcloud logging read "protoPayload.authenticationInfo.principalEmail=\"$RUNNER\" AND logName=\"projects/$P/logs/cloudaudit.googleapis.com%2Factivity\"" \
     --project="$P" --freshness=7d --format="table(timestamp, protoPayload.methodName, protoPayload.resourceName)"
   gcloud projects get-iam-policy "$P"
   gcloud storage buckets get-iam-policy "gs://$STATE_BUCKET"
   gcloud billing accounts get-iam-policy "$BILLING_ACCOUNT_ID"
   ```
   and the provider (2.1.5, "Provider state").
6. Revert unexpected changes through a reviewed plan (a new dispatch after a PR) or the console as the owner.
7. Record what happened and when on issue #126. Create a new key only after the cause is understood.

#### 2.1.5 Verification (design 6)

Run a baseline before `identity-add` and the table after each stage. Evidence goes on issue #126.

| Check | Pass condition and command |
| --- | --- |
| Pre-approval hashes | `preflight` hashes equal those of the approved implementation merge commit (2.1.3 step 4 commands). |
| Plan review | The guard table matches the stage's expected set (2.1.3 step 5); the plan SHA-256 in the plan summary is the one the apply job checked (apply fails otherwise). |
| Post-apply drift | The apply job summary shows "Post-apply drift check passed (exit 0)." (`terraform plan -detailed-exitcode` exited 0). |
| Provider state | Live provider shows the exact ID-based condition; after `identity-prune`, no slug mappings (non-secret fields only): see below. |
| Verify deployer identity | `verify-deployer-identity.yml` is **unregistered** (it exists only on `development`, so `gh workflow run` returns 404) until the owner extends the stub to it (design 12.11 Q1, recommended: no). Documented fallback: the `Deploy dev` authentication step (next row), which is a real dev deploy (Terraform plan and apply, image build, traffic shift) and needs its own owner authorisation. If the stub was extended: `gh workflow run verify-deployer-identity.yml --repo "$GH_REPO" --ref development -f environment=dev`; require an executed and successful `verify` job. |
| Registration and dry run | Item 6a: `bootstrap-apply.yml` listed by `gh api "repos/$GH_REPO/actions/workflows"`, the stub blob on `main` equals `9398e91b4a6224305e4cfc8fb9e031f90e08238b`, and the T1 dry run (`--ref development`, zero `expected_commit`) ran the `development` copy (jobs `preflight`, `plan`, `apply`) and stopped at `preflight`. On each real dispatch (T2) confirm `headBranch` `development`, `headSha` equal to the recorded SHA and those job names (2.1.3 step 3). |
| Deploy dev auth | A `Deploy dev` run (dispatch `gh workflow run deploy-dev.yml --repo "$GH_REPO" --ref development`, or the next run after the freeze) reaches a green `google-github-actions/auth` step. |
| Planner and deployer paths | A same-repository PR touching `infra/**` gets a successful `plan-dev` (do not merge it during the freeze); `Deploy dev` still reads and writes the `app/` state. |
| queueAdmin sufficiency | `gcloud projects get-iam-policy "$P" --flatten="bindings[].members" --filter="bindings.role=roles/cloudtasks.queueAdmin AND bindings.members:serviceAccount:deployer@$P.iam.gserviceaccount.com" --format="value(bindings.role)"` prints the role after `identity-add`; a real dev `Deploy dev` plan and apply of `infra/app` then creates and reads the Cloud Tasks queue and its IAM without permission errors and with exit 0 drift. A missing permission is named and handled as a change request. |
| Negative checks | Tokens from another repository, another owner or the wrong branch are rejected (ADR-011 migration step 3 and AC-2 negative claim and ref checks). |
| Plan removal | `gcloud storage ls --all-versions "gs://$STATE_BUCKET/bootstrap-plans/**"` fails with "matched no objects" (no live or noncurrent plan object remains). |
| Decommission | See 2.1.6. |

Provider state (read only). Take the pool and provider from the repository variable instead of guessing:

```sh
WIF=$(gh variable get DEV_GCP_WIF_PROVIDER --repo "$GH_REPO")   # projects/<NUMBER>/locations/global/workloadIdentityPools/<POOL>/providers/<PROVIDER>
POOL=$(printf '%s' "$WIF" | sed -n 's#.*/workloadIdentityPools/\([^/]*\)/providers/.*#\1#p'); PROVIDER=${WIF##*/}
gh api "repos/$GH_REPO" --jq '"repository_id=\(.id) owner_id=\(.owner.id)"'
gcloud iam workload-identity-pools providers describe "$PROVIDER" --workload-identity-pool="$POOL" --location=global --project="$P" \
  --format="yaml(attributeCondition, attributeMapping)"
```

Expected condition: `assertion.repository_id == "<REPOSITORY_ID>" && assertion.repository_owner_id == "<OWNER_ID>"`. After `identity-add` the mapping keeps the legacy `attribute.repository` and `attribute.repository_ref` plus the two ID mappings; after `identity-prune` neither legacy key is present.

#### 2.1.6 Decommission checklist (design 3, "Deletion")

After the last stage and its verification, in order:

1. Delete any remaining key and verify that only system-managed keys remain: `gcloud iam service-accounts keys list --iam-account="$RUNNER" --project="$P" --managed-by=user` prints nothing (and `--managed-by=system` shows what Google manages).
2. Delete the environment secrets: `gh secret delete BOOTSTRAP_SA_KEY --env bootstrap-dev --repo "$GH_REPO"` and `gh secret delete BOOTSTRAP_BILLING_ACCOUNT_ID --env bootstrap-dev --repo "$GH_REPO"`; `gh secret list --env bootstrap-dev --repo "$GH_REPO"` shows none.
3. Remove the runner's billing-account binding and verify it:
   ```sh
   gcloud billing accounts remove-iam-policy-binding "$BILLING_ACCOUNT_ID" --member="serviceAccount:$RUNNER" --role="roles/billing.costsManager"
   gcloud billing accounts get-iam-policy "$BILLING_ACCOUNT_ID" --flatten="bindings[].members" --filter="bindings.members:bootstrap-runner" --format="value(bindings.role)"   # empty
   ```
4. Delete the service account: `gcloud iam service-accounts delete "$RUNNER" --project="$P"`.
5. List the project IAM policy and remove the dangling `deleted:serviceAccount:bootstrap-runner...` members and every expired conditioned binding left by the stages:
   ```sh
   gcloud projects get-iam-policy "$P" --flatten="bindings[].members" --filter="bindings.members:bootstrap-runner" --format="table(bindings.role, bindings.members, bindings.condition.title)"
   gcloud projects remove-iam-policy-binding "$P" --member="deleted:serviceAccount:bootstrap-runner@$P.iam.gserviceaccount.com?uid=<UID>" --role="<ROLE>" --all
   ```
   Repeat for each of the six roles; if your `gcloud` lacks `--all`, pass the exact `--condition` shown by the listing. Re-run the first command until it prints nothing.
6. Delete the environment and verify: `gh api -X DELETE "repos/$GH_REPO/environments/bootstrap-dev"`, then `gh api "repos/$GH_REPO/environments/bootstrap-dev"` returns 404.
7. Merge a PR that removes `.github/workflows/bootstrap-apply.yml`, `infra/bootstrap/workflow/` and `infra/bootstrap/guard/` (decision D4), together with what depends on them (the repository checks and tests for them, and the references to them in README and this section), with its own exact-head merge decision. It is the only merge allowed while `development` is frozen.
   The registration stub on `main` (design 12.9) is the same path and stays inert, but it must leave too: disable it as the immediate switch-off (`gh workflow disable bootstrap-apply.yml --repo "$GH_REPO"`) or remove it together with the real workflow (it leaves `main` with the next approved promotion that carries this removal, or by a main-based removal PR with the same gating as its delivery). Record on issue #126 when the stub leaves `main`.
8. Record the time of every step on issue #126 (`gh issue comment 126 --repo "$GH_REPO" --body "<times>"`). The freeze on `development` ends here.

#### 2.1.7 First-real-run confirmations (QA on #135 and #142, for #138)

Confirm and record each on the first real run, reading the run with `RUN_ID`:

| Confirmation | How |
| --- | --- |
| No key file remains after the run | In each job the `Post Authenticate with the bootstrap runner key` step and `Remove Terraform output, the plan files and the key` succeeded: `gh run view "$RUN_ID" --repo "$GH_REPO" --json jobs --jq '.jobs[] \| {name, steps: [.steps[] \| select(.name \| test("Post\|Remove")) \| {name, conclusion}]}'`. |
| gcloud uses the exported credential file | The `plan` job's state-object check and plan upload succeed (the job has no other credential), and the audit log query of the leak response step 5 shows the runner principal for the apply. |
| The "matched no objects" delete-check text | The `Delete every generation of the stored plan` step is green, and the manual check in the verification table prints "matched no objects". |
| The public log and summary contain no billing ID or key fields | `gh run view "$RUN_ID" --repo "$GH_REPO" --log \| grep -c -F -- "$BILLING_ACCOUNT_ID"` and `... \| grep -c -E 'private_key\|client_email\|"type": *"service_account"'` both print 0; read each job summary for the same. |
| Both approval prompts show the expected commit | Recorded per 2.1.3 steps 4 and 6 (`headSha` equals `$RECORDED_SHA`). |
| The live bucket has the 24 hour `bootstrap-plans/` lifecycle rule | `gcloud storage buckets describe "gs://$STATE_BUCKET" --format=json \| jq '.lifecycle_config // .lifecycle'` shows a Delete rule of age 1 and one of 1 day since noncurrent, both for prefix `bootstrap-plans/`, and the original 30 day rule unchanged. |
| Soft delete setting accepted or set | The decision of precondition 8, recorded on issue #126. |

## 3. Repository variables

Set the variables for the environment (Settings, Secrets and variables, Actions, Variables). None is a secret. Names come from `.github/workflows/deploy-dev.yml` and `terraform-plan.yml`. Run in the bootstrap copy directory of that environment (`$HOME/archibot-bootstrap-$ENV`, not a git repository, which is why `GH_REPO` from section 0 must be set):

```sh
gh variable set DEV_GCP_WIF_PROVIDER  --body "$(terraform output -raw workload_identity_provider)"
gh variable set DEV_GCP_DEPLOYER_SA   --body "$(terraform output -raw deployer_service_account_email)"
gh variable set DEV_GCP_PLANNER_SA    --body "$(terraform output -raw planner_service_account_email)"
gh variable set DEV_GCP_PROJECT_ID    --body "$P"
gh variable set DEV_OWNER_EMAIL       --body "<owner-email>"
```

For prod, `terraform-plan.yml` reads `PROD_GCP_WIF_PROVIDER`, `PROD_GCP_PLANNER_SA`, `PROD_GCP_PROJECT_ID`, `PROD_OWNER_EMAIL`, `PROD_TF_EXTRA_VARS`. `deploy-prod.yml` reads `PROD_GCP_WIF_PROVIDER`, `PROD_GCP_DEPLOYER_SA` (the deployer output, same command as the dev one), `PROD_GCP_PROJECT_ID`, `PROD_OWNER_EMAIL`, `PROD_IAP_OAUTH_CLIENT_ID`, `PROD_SECRETS_READY`, `PROD_TF_EXTRA_VARS`, and also `DEV_GCP_PROJECT_ID` (the source registry of the digest copy). Like dev, a missing required variable skips the run with a warning and `PROD_SECRETS_READY` not `true` or `PROD_IAP_OAUTH_CLIENT_ID` unset makes it apply only.

Later, after the secrets exist (section 4, step 4):

```sh
gh variable set DEV_IAP_OAUTH_CLIENT_ID --body "<id>.apps.googleusercontent.com"
gh variable set DEV_SECRETS_READY       --body "true"
```

Optional `DEV_TF_EXTRA_VARS` is a JSON object of other non-secret `infra/app` variables such as `ask_daily_limit`, `ask_min_score` and `ask_top_k` (same for `<ENV>_TF_EXTRA_VARS` in the plan workflow); `region` is not read from it: both deploy workflows pass their own `REGION` value to Terraform so the two cannot diverge. **When dev uses `prod_deployer_email`, put it here** (`{"prod_deployer_email":"deployer@prod-archibot.iam.gserviceaccount.com"}`), otherwise the next CI apply removes the prod read binding. Behaviour when variables are missing (`deploy-dev.yml`, step "Check configuration"): `DEV_GCP_WIF_PROVIDER`, `DEV_GCP_DEPLOYER_SA`, `DEV_GCP_PROJECT_ID` or `DEV_OWNER_EMAIL` unset makes the run end with a "Deploy dev skipped" warning and nothing is applied; `DEV_SECRETS_READY` not `true` or `DEV_IAP_OAUTH_CLIENT_ID` unset makes it apply Terraform only ("apply only" warning).

## 4. First deploy (staged: `secrets_ready`)

Source: `README.md` (App infrastructure, Owner steps), `infra/app/variables.tf`, `infra/app/main.tf`, ADR-006.

1. **First apply with the placeholder image and `secrets_ready = false`** (the defaults). The workflow lives on `development`, so for the very first apply use your own credentials; later applies run in CI as the `deployer`.
   ```sh
   cd "$REPO_ROOT/infra/app"
   cp env/$ENV.tfvars.example env/$ENV.tfvars     # set owner_email; add prod_deployer_email for dev if used
   terraform init -backend-config=env/$ENV.backend.hcl
   terraform plan  -var-file=env/$ENV.tfvars
   terraform apply -var-file=env/$ENV.tfvars
   ```
   Creates: Artifact Registry repo `archivist`, corpus bucket `<project>-corpus` (versioned), Firestore `(default)` (delete protection on, PITR off), secret containers `gemini-api-key` and `iap-oauth-client-secret` (no versions), service accounts `archivist-runtime` and `archivist-ingest`, Cloud Run service `archibot` (IAP on, max 1 instance, running the placeholder `us-docker.pkg.dev/cloudrun/container/hello`), job `archivist-ingest`, IAP bindings for the owner and the deployer. The service and job carry no secret references and no IAP settings yet. If it fails midway, fix the cause and re-run; Terraform resumes from state.
2. **Add the secret versions** (values come from your clipboard; never paste them into files or chat):
   ```sh
   gcloud secrets versions add gemini-api-key --data-file=- --project "$P"            # paste key, Ctrl-D
   gcloud secrets versions add iap-oauth-client-secret --data-file=- --project "$P"   # paste OAuth client secret, Ctrl-D
   ```
3. **Second apply with `secrets_ready = true`.** Uncomment and set `iap_oauth_client_id` and `secrets_ready = true` in `env/$ENV.tfvars`, then:
   ```sh
   terraform apply -var-file=env/$ENV.tfvars
   ```
   Flipping the flag before step 2 fails the plan because the secret version is missing. The IAP OAuth client secret ends up in Terraform state (T12, accepted; private versioned state bucket).
4. **Set the repository variables** `DEV_IAP_OAUTH_CLIENT_ID` and `DEV_SECRETS_READY` (section 3) so CI applies the same values; keep local tfvars and variables identical to avoid drift.
5. **First image deploy.** Merge into `development` (or run `gh workflow run deploy-dev.yml --ref development`). The run: plan with destroy guard, apply, drift check, build and push `sha-<commit>`, deploy the digest with `--no-traffic --tag cand-<sha7>`, smoke through IAP, shift traffic, set the same digest on `archivist-ingest`. Because the serving image is still outside our repository, this is the first deploy: `/health` 503 and `/api/ask` `not_ready` are accepted as warnings (SAD first-deploy exception). Read the job summary (digest, candidate and previous revision, smoke, shift, drift exit code).
6. **First ingest** (section 5), after which `/health` returns the index version. The index loader and `/health` (issue #14) are part of the application image; they reach an environment with the first image deploy after the epic PR #46 is merged into `development`.

If the run only prints warnings and applies nothing, see the variable behaviour at the end of section 3.

## 5. Ingest and re-ingest

Source: `archibot/ingest.py` (`main`, `run`, `embed_with_resume`, `prune`), `infra/app/main.tf` (`google_cloud_run_v2_job.ingest`, command `python -m archibot.ingest`, timeout `3600s`, no retries), `archibot/index.py`.

1. **Confirm A2 recorded.** Stop unless the owner's A2 personal-use statement (BRD row A2, BR-012, AC-015) is on record and the owner has confirmed it for this environment. Record the confirmation in the release or ingest record (GitHub comment on the deployment issue) before any real-PDF upload.
2. **Upload the PDF** (exactly one `.pdf` under `source/`, or pass `--pdf` to choose):
   ```sh
   gcloud storage cp "./<file>.pdf" "gs://$BUCKET/source/<file>.pdf" --project "$P"
   gcloud storage ls "gs://$BUCKET/source/"
   ```
3. **Run the job** (the job already has the env vars `CORPUS_BUCKET`, `EMBEDDING_MODEL_ID`, `PRIMARY_MODEL_ID`, `FALLBACK_MODEL_ID`, `MODEL_BACKEND` and `GEMINI_API_KEY` from Secret Manager; the only argument is the edition):
   ```sh
   gcloud run jobs execute "$JOB" --region "$REGION" --project "$P" \
     --args="--edition=<edition and printing>" --wait
   ```
   gcloud splits `--args` on commas, so the edition text must not contain a comma (see `gcloud topic escaping`). For a value that needs commas, change the delimiter: `--args="^@^--edition=<edition, with commas>@--pdf=<file>.pdf"`. To choose among several PDFs add `--pdf`: `--args="--edition=<edition>,--pdf=<file>.pdf"`. The job exits 0 on success and 1 on any failure (`IngestError`, `ConfigError` or an unexpected error); `--wait` returns that status.
4. **Read the log** (counts and coverage only; the job never logs corpus text, prompts or keys):
   ```sh
   gcloud logging read "resource.type=\"cloud_run_job\" AND resource.labels.job_name=\"$JOB\"" \
     --project "$P" --freshness=1d --limit=50 --format='value(textPayload)'
   ```
   Success line: `ingest done: version=<sha256>-<utc> chunks=<n> outline_coverage=<%> page_label_coverage=<%> text_page_coverage=<%> merged_outline_entries=<n> embedding_model=<id> embedding_dims=<n> pruned=<n>`. Check that the chunk count is plausible for the book, `page_label_coverage` is high (the job fails when more than 10 percent of outline-covered pages lack a printed page label) and `embedding_model` equals the configured `embedding_model_id`. If the edition, PDF sha256 and embedding model equal the current manifest the log says `index <version> is already current; nothing to do`.
5. **Verify the index in the bucket:**
   ```sh
   V="$(gcloud storage cat "gs://$BUCKET/index/current" --project "$P")"; echo "$V"
   gcloud storage cat "gs://$BUCKET/index/$V/manifest.json" --project "$P" | jq .
   gcloud storage ls "gs://$BUCKET/index/"
   ```
   The manifest records edition, `pdf_sha256`, `embedding_model`, `embedding_dims`, `chunk_count`, `pages`, coverage and `created_utc`. The pointer `index/current` is written only after `chunks.jsonl` and `manifest.json` are complete.
6. **Roll a revision so the service loads the new index, then check `/health`** (section 8, "Roll a revision"; section 6 for the request). Expected: 200 with the index version. The app loads the index once at startup and never reloads it, so a new revision is always needed. See section 6.1 for `/health`.
7. **Retention.** The job keeps the newest 3 index folders (`index/<sha256>-<utc>/`) and the current one, and deletes older ones after a successful run. After an ingest the bucket therefore holds the new version plus the 2 newest older ones, so there are 2 versions to roll back to (8.3). Separately, the bucket lifecycle rules (`infra/app`) delete a noncurrent copy of an overwritten object (such as `source/<file>.pdf` or `index/current`) after 30 days, or when 3 newer versions of it exist, so the live object plus 2 noncurrent copies remain. Partial embedding progress lives in `work/<key>/` and is deleted after success.

**Resume and Busy.** The job saves each embedding batch of 100 chunks. If the free embedding quota is exhausted it waits (5 s doubling to 300 s, honouring the retry-after) for up to 3000 s, then fails with `embedding model stayed busy ...; progress is saved, rerun the job later to resume`. Re-run the same command later; saved batches are reused. If it fails before any batch with "nothing was embedded yet", wait for quota reset and re-run. The free Gemini daily quota resets at midnight Pacific time, which is 08:00 UTC in winter (PST, UTC-8) and 07:00 UTC in summer (PDT, UTC-7); `archibot/models.py` assumes 08:00, so its estimate is up to an hour late in summer, and any retry-after the app reports is capped at 300 s (`RETRY_AFTER_CAP_S`), so a longer wait than that means waiting for the reset.

**Re-ingest** (a new printing, a new edition text or a changed `embedding_model_id`): repeat steps 1 to 6 (upload the new PDF; remove or choose with `--pdf` so only one PDF is selected). The previous index versions stay available for rollback (the 2 older ones that remain, step 7). A new source book (for example TOGAF) is a separate architecture change that repeats the trial (AC-018).

Common ingest failures (`archibot/ingest.py`): `expected exactly one PDF under source/`; `PDF has no printed page labels`; `PDF has no outline`; `embedding model differs from EMBEDDING_MODEL_ID; refusing` (the job env and the client disagree: do not proceed, re-check the `embedding_model_id` Terraform variable); `missing env: GEMINI_API_KEY` (job applied before `secrets_ready = true`); `ingest_embed_rejected status=<code> model=<id> batch=<n>` on an embedding batch with the OpenRouter backend (a 422 content-screening or 402 credit-limit response, see 10.6 item 3).

## 6. IAP access check

Run after the first traffic shift and after any IAP change (issue #24 records the results).

```sh
URL="$(gcloud run services describe "$SERVICE" --region "$REGION" --project "$P" --format='value(status.url)')"
curl -sS -o /dev/null -w '%{http_code} %{redirect_url}\n' "$URL/"      # unauthenticated
gcloud run services get-iam-policy "$SERVICE" --region "$REGION" --project "$P"
gcloud iap web get-iam-policy --resource-type=cloud-run --service="$SERVICE" --region="$REGION" --project "$P"
```

- **Unauthenticated:** a 3xx redirect whose location is on `accounts.google.com`, never a 2xx.
- **Run invoker:** the `get-iam-policy` output lists `roles/run.invoker` for `serviceAccount:service-<PROJECT_NUMBER>@gcp-sa-iap.iam.gserviceaccount.com` only, and no `allUsers`.
- **IAP accessors:** `roles/iap.httpsResourceAccessor` for the owner user and the `deployer` service account only.
- **Owner allowed:** open `$URL` in a browser signed in as the owner; expect the Archibot page. `$URL/health` shows `status` and `index_version` once an index is loaded.
- **Second Google account refused:** open `$URL` in a private window signed in as a different Google account; expect the IAP access-denied page, not the app. Record performer, time and revision.
- **No drift:** `cd "$REPO_ROOT/infra/app" && terraform init -backend-config=env/$ENV.backend.hcl && terraform plan -detailed-exitcode -var-file=env/$ENV.tfvars` exits 0.

### 6.1 `/health` (issue #14)

Written against `archibot/api.py` and `archibot/index.py` as merged into `epic/5` (merge 7770feb, checked at 9ca8fbf). A serving revision that predates this endpoint (for example the placeholder image) has no `/health`; the smoke test of the first image from `development` runs against the candidate revision, which does, so the accepted first-deploy 503 applies. The probe is exempt from the access check but is still behind IAP.

- 200: `{"status":"ok","index_version","build","edition","chunk_count","embedding_model"}`.
- 503: `{"status":"not_ready","reason":"<code>"}`, with these reasons and actions:
  - `loading`: the index is still loading (only observable before the server listens; retry).
  - `no_index`: no `index/current`; run the ingest (section 5), then roll a revision (8.4).
  - `invalid_index`: `index/current` points to an incomplete or wrong-schema version; fix the pointer (8.3) or re-ingest, then roll a revision.
  - `embedding_mismatch`: the index manifest model or dimensions differ from `EMBEDDING_MODEL_ID` and the code constant; point to a matching version (8.3) or re-ingest with the configured model, then roll a revision.
  - `load_error`: storage or configuration error while loading; read the service log (`index_load_error <type>`), check the runtime service account's bucket read access, then roll a revision.

The index is loaded once at startup, never reloaded. Behaviour of the other endpoints (all errors use the `{error, message}` envelope of `docs/architecture/contracts/openapi.yaml`; a missing or unlisted principal is 403 `forbidden`, never 401):

- `POST /api/ask`: 200 with `status` one of `answered_full`, `answered_partial`, `out_of_scope`, `no_passage`, `clarify`; 400 `validation`; 429 `daily_limit` (with `Retry-After` until 00:00 UTC) once `ask_daily_limit` model calls were counted for the day (UTC) in the shared Firestore document `usage_counters/<YYYY-MM-DD>` (`total`, `interactive`, `evaluation`; it survives restarts and is shared with the evaluation worker, which stops at `EVALUATION_DAILY_LIMIT`, default 150, so 50 calls stay available to Ask; a counter store failure returns 500 `internal` and never allows the call); 503 `not_ready` while no index is loaded (see the reasons above); 503 `busy` with a `Retry-After` header (seconds, at most 300) when both generation models, or the embedding model, are unavailable (10.6); 500 `internal` for an unexpected error, with a generic message.
- `GET /api/entries`, `PATCH`, `DELETE` need only Firestore and keep working while asks are `not_ready` or `busy`: list returns up to 500 saved entries, `PATCH` changes the question or answer (the citations are fixed when saved), `DELETE` answers 204 and 404 for an id that does not exist. `POST /api/entries` also needs the index (503 `not_ready` without it) because it rebuilds the citations from the cited passage ids. A Firestore failure is 500 `internal` ("Saved entries are unavailable.") with only the exception class in the log.

## 7. Routine deploy

Merging a human-approved PR into `development` triggers `.github/workflows/deploy-dev.yml` (also `gh workflow run deploy-dev.yml --ref development`). Follow it with `gh run list --workflow deploy-dev.yml --limit 3` and `gh run view <run-id>`; the job summary is the deployment record (commit, image digest, candidate revision, previous revision, first-deploy flag, smoke, traffic shift, drift exit code, model IDs). The workflow, in order: Terraform plan with destroy guard (fails if the plan deletes or replaces the Firestore database or a storage bucket), apply of that saved plan, drift check (exit 0 required), build and push `sha-<commit>` with the digest captured, record and pin the serving revision, `gcloud run deploy --image <repo>@<digest> --no-traffic --tag cand-<sha7>` with the service environment from `terraform output service_runtime` (ADR-009), a check that the candidate's env matches that output (`env-matches`, fails before any traffic moves), smoke of the candidate URL through IAP (`/`, `/health`, `GET /api/entries`, one `POST /api/ask`; `busy` is a warning), traffic shift to the candidate and the same digest on `archivist-ingest`. Terraform does not change the service environment after creation (ADR-009), so an env or config change in `infra/app` takes effect on the candidate of the same run and is verified before traffic moves. A Terraform change to another template field (service account, scaling, resources, probe) can still return Cloud Run 409 `Revision named ... already exists`: deploy a no-traffic revision with the target values, re-run the apply, and raise an issue to widen ADR-009. A failing smoke leaves traffic on the previous revision and the failing revision stays without traffic for diagnosis; open a defect. A failure while shifting rolls traffic back to the previous revision automatically. After the API shift the `worker` job rolls the private evaluation worker the same way (10.8) and rolls the API back too if the worker rollout fails.

Housekeeping: each deploy leaves a `cand-<sha7>` tag; prune with `gcloud run services update-traffic "$SERVICE" --region "$REGION" --project "$P" --remove-tags=cand-<sha7>`. Only one deploy runs at a time (`concurrency: deploy-dev`, never cancelled, because cancelling an apply leaves a state lock).

## 8. Rollback

### 8.1 Traffic to the previous revision (seconds, no rebuild)

```sh
gcloud run revisions list --service "$SERVICE" --region "$REGION" --project "$P"
gcloud run services update-traffic "$SERVICE" --region "$REGION" --project "$P" --to-revisions=<previous-revision>=100
```

The previous revision name is in the deploy job summary. The rolled-back revision serves its own matching UI (hashed asset names). Then fix or revert through the normal gates. In prod this is an emergency step recorded in the release record and the follow-up fix uses the hotfix process (section 11). The next deploy pins traffic to whatever revision serves, so a manual rollback does not break the workflow.

### 8.2 Image digest

To return to a specific earlier image (and to keep the ingest job on a matching image):

After a failed `worker` job of the deploy workflows the API and worker traffic are restored but the ingest job stays on the new image: run the last command below with the previous digest to restore it (see 10.8, Rollout and rollback).

```sh
gcloud artifacts docker images list "$REPO" --include-tags --project "$P"     # tags are sha-<commit>
D="sha256:<digest>"
gcloud run deploy "$SERVICE" --image "$REPO@$D" --region "$REGION" --project "$P" --no-traffic --tag cand-manual --quiet
# smoke the candidate URL (section 6 style), then:
gcloud run services update-traffic "$SERVICE" --region "$REGION" --project "$P" --to-revisions=<new-revision>=100
gcloud run jobs update "$JOB" --image "$REPO@$D" --region "$REGION" --project "$P" --quiet
```

The registry keeps only the 2 most recent images (cleanup policy, to stay inside the Artifact Registry free tier), so only the last two digests can be rolled back to or promoted. An older dev image must be rebuilt through a new development merge or the hotfix path.

### 8.3 Bad index (pointer rollback)

After an ingest only the new version and 2 older ones remain, so there are at most 2 versions to roll back to. Pick an older complete version and point `index/current` at it. **Its manifest `embedding_model` and `embedding_dims` must equal the configured values** (`embedding_model_id` and the code constant 768); otherwise the new revision reports `/health` 503 `embedding_mismatch` (6.1). Check first:

```sh
gcloud storage ls "gs://$BUCKET/index/"
: "${OLD:?export OLD=<sha256>-<utc> first (a version from the listing above)}"
if gcloud storage cat "gs://$BUCKET/index/$OLD/manifest.json" --project "$P" \
     | jq '{embedding_model, embedding_dims, edition, chunk_count}' \
   && gcloud storage ls "gs://$BUCKET/index/$OLD/chunks.jsonl" --project "$P"; then
  printf %s "$OLD" | gcloud storage cp - "gs://$BUCKET/index/current" --project "$P"
else
  echo "ABORT: $OLD is not a complete index version; index/current unchanged" >&2
fi
gcloud storage cat "gs://$BUCKET/index/current" --project "$P"
```

Then roll a revision (8.4) so the service reloads the pointer. The pointer file is a plain text version name; the old value is also kept as a noncurrent object for 30 days (`gcloud storage ls -a "gs://$BUCKET/index/current"`). Re-running ingest with the same PDF, edition and embedding model as the (rolled-back) current manifest does nothing; to ingest again, change the edition text or the PDF.

### 8.4 Roll a revision (reload the index or a rotated secret)

The SAD names `gcloud run services update archivist --update-env-vars INDEX_REFRESH=<utc>`. That adds an environment variable that `infra/app` does not manage, so the next drift check (`plan -detailed-exitcode`) would report a change. `infra/app` ignores changes to template labels, so use a label instead (label values: lowercase letters, digits, hyphens, underscores):

```sh
gcloud run services update "$SERVICE" --region "$REGION" --project "$P" --update-labels="index-refresh=<utc-digits>"
gcloud run services describe "$SERVICE" --region "$REGION" --project "$P" --format='value(status.latestCreatedRevisionName)'
gcloud run services update-traffic "$SERVICE" --region "$REGION" --project "$P" --to-revisions="<that-revision>=100"
```

Traffic is pinned to a named revision by the deploy workflow, so the new revision receives none until the last command. **(live run #24)** Confirm that the label-created revision appears, takes traffic, and leaves `terraform plan -detailed-exitcode` at exit 0. If the plan reports a service-level `labels` change, remove the label with `--remove-labels=index-refresh` and use the SAD command instead. The label roll is deliberate: the SAD names `INDEX_REFRESH`, but an env var outside Terraform would show as drift on every plan, whereas template labels are in `ignore_changes`. This deviates from the SAD wording on purpose; if #24 shows a problem, fall back to the SAD command and re-apply Terraform afterwards to remove the variable.

## 9. Production promotion

Per the SAD (CI and delivery, ADR-006). Everything about the workflow itself (triggers, variables, steps, guards): `.github/workflows/deploy-prod.yml` (issue #22 merged into `epic/5` at 9ca8fbf; hotfix path and integrity checks from issue #43). The steps below follow the SAD and that file; the workflow itself is exercised only at the first production promotion.

1. Prod prerequisites: sections 1 to 4 for `prod` (project, billing, bootstrap, OAuth client, secrets, first staged apply with the prod values). Create the GitHub environment `prod` (Settings, Environments) with required reviewers and a deployment-branch rule limited to `main`, as for `dev`; the workflow would otherwise create it unprotected on the first run. The branch rule matches the prod WIF binding to `refs/heads/main`. The dev apply must include `prod_deployer_email` so the prod deployer can read the dev Artifact Registry repository (`infra/app` `google_artifact_registry_repository_iam_member.prod_reader`).
2. Open the promotion PR from `development` into `main`. It must be merged with a **merge commit** (squash and rebase fail at `HEAD^2` by design), and a plain two-parent merge: a third parent (octopus) is rejected. `main`'s tree must equal the development tip's tree, so every hotfix on `main` must already be merged back into `development`; otherwise the run fails before any GCP call and the error names both trees (fix: merge `main` into `development`, wait for its dev deploy, promote again). **Before merging, wait for the `deploy-dev` run of the exact development tip to finish green**: it adds the `verified-<sha>` tag after smoke and traffic shift, and the prod lookup requires that tag (an image that only has `sha-<sha>`, or no image yet, fails with a clear error before anything is applied; wait or fix the dev deploy, then re-run `deploy-prod` via `workflow_dispatch` on `main`). The PR records the image digest. The owner's human production decision covers that exact PR head.
3. On the push to `main`, `deploy-prod.yml` resolves the development commit, looks up `verified-<dev commit>` in the dev registry and copies that digest to prod (no rebuild, `--prefer-index=false` keeps the single-manifest digest that deploy-dev built with `--provenance=false`), applies Terraform with the destroy guard, deploys a no-traffic candidate, smokes it through IAP, shifts traffic and updates the ingest job image. Read its job summary for digest and revisions.
4. The owner uploads the PDF and runs the first prod ingest (section 5 with `ENV=prod`, A2 confirmation included), rolls a revision (8.4), and runs the IAP checks (section 6).
5. Prod rollback is 8.1 to 8.4 with the prod project; treat it as an emergency (section 11).

## 10. Recovery

### 10.1 Saved entries (Firestore)

Point-in-time recovery is off and there is no scheduled export: a deleted entry is gone. The database has delete protection (`delete_protection_state = "DELETE_PROTECTION_ENABLED"`), `prevent_destroy`, and CI refuses plans that delete it. The only recovery path is an export you take beforehand, so take one before any risky change:

```sh
STAMP="$(date -u +%Y%m%dT%H%M%SZ)"
gcloud firestore export "gs://$BUCKET/exports/$STAMP" --project "$P"
gcloud storage ls "gs://$BUCKET/exports/$STAMP/"
```

If the export fails with a permission error on the bucket, the error names the principal; grant it a storage role on the corpus bucket by hand and record a Terraform follow-up. `roles/storage.objectUser` may not be enough, because the export may also need to read bucket metadata (for example `storage.buckets.get`, which `roles/storage.legacyBucketWriter` includes); adjust to what the error asks for. **(live run #24)** The export has not been run yet.

**DANGER, restore.** The import writes the documents of the export back and **reverts every entry with the same ID to the exported content**, undoing later edits; it does not delete newer entries. Take a fresh export first (the commands above) so the current state stays recoverable, and only then:

```sh
gcloud firestore import "gs://$BUCKET/exports/$STAMP/$STAMP.overall_export_metadata" --collection-ids=entries --project "$P"
```

Use the actual metadata file name printed by the `ls` above. After an accidental database deletion attempt: delete protection blocks it; to remove it on purpose, change the Terraform setting through a reviewed PR first.

### 10.2 Corpus bucket (PDF, index)

The bucket is versioned and has `force_destroy = false` and `prevent_destroy`. Restore a deleted or overwritten object from a noncurrent generation (kept 30 days):

```sh
gcloud storage ls -a "gs://$BUCKET/source/<file>.pdf" --project "$P"      # shows #<generation>
gcloud storage cp "gs://$BUCKET/source/<file>.pdf#<generation>" "gs://$BUCKET/source/<file>.pdf" --project "$P"
```

A lost index is rebuilt by re-running ingest (section 5) from the PDF; a lost PDF is re-uploaded from the owner's copy.

### 10.3 Terraform state and locks

State: bucket `<project>-tfstate`, prefix `app` (`bootstrap` once migrated), versioned, noncurrent versions kept 30 days, GCS native locking.

- **Stuck lock** (a failed run left a lock): confirm no apply is running (`gh run list --workflow deploy-dev.yml`), then from `"$REPO_ROOT/infra/app"` after `terraform init -backend-config=env/$ENV.backend.hcl` run `terraform force-unlock <lock-id>` (the ID is in the error message), as the owner. **DANGER:** unlocking while an apply is still running can corrupt state; verify that no `deploy-dev`, `deploy-prod` or local apply is in progress first.
- **Corrupt or wrong state:** **DANGER:** copying over the state object replaces the current state, and a later apply acts on it. Stop all applies (pause deploys), download the current object as a backup first (`gcloud storage cp "gs://$P-tfstate/app/default.tfstate" ./state-backup.tfstate`), then list and restore the previous version:
  ```sh
  gcloud storage ls -a "gs://$P-tfstate/app/" --project "$P"
  gcloud storage cp "gs://$P-tfstate/app/default.tfstate#<generation>" "gs://$P-tfstate/app/default.tfstate" --project "$P"
  terraform plan -var-file=env/$ENV.tfvars      # check the result before any apply
  ```
- **Lost Workload Identity or IAP configuration:** re-apply `infra/bootstrap` (from your bootstrap copy directory) or `infra/app` as the owner.
- **State bucket deleted:** the bucket is created by bootstrap and not protected from the owner; recreate it with `terraform apply` of `infra/bootstrap`, then restore state from your latest copy or re-import resources (`terraform import`), reviewing the plan first.

### 10.4 Lost or leaked secrets

- **Gemini API key** (lost, leaked or abused): create a new key in the unbilled AI Studio project, restricted as in section 1; add a version, disable the old one, roll a revision and the job picks it up at its next run:
  ```sh
  gcloud secrets versions add gemini-api-key --data-file=- --project "$P"     # paste key, Ctrl-D
  gcloud secrets versions list gemini-api-key --project "$P"
  gcloud secrets versions disable <old-version> --secret=gemini-api-key --project "$P"
  ```
  then 8.4. The service reads `version = "latest"` when a revision starts. Never log or paste the key; delete the leaked key in AI Studio.
- **IAP OAuth client secret:** rotate it in the console, add a version of `iap-oauth-client-secret` (as above), then re-apply `infra/app` (`terraform apply -var-file=env/$ENV.tfvars`, or let CI do it with the same variable values) so `google_iap_settings` takes the new secret.
- **IAP lockout (break-glass):** with your own `gcloud` login, restore the accessor binding, then make Terraform agree (a reviewed `infra/app` change or re-apply):
  ```sh
  gcloud iap web add-iam-policy-binding --resource-type=cloud-run --service="$SERVICE" --region="$REGION" \
    --member="user:<owner-email>" --role="roles/iap.httpsResourceAccessor" --project "$P"
  ```
  **(live run #24)** Confirm the flags with `gcloud iap web add-iam-policy-binding --help` at first use.

### 10.5 Budget alert response

Alerts (50, 90, 100 percent actual, 100 percent forecast of 5 EUR a month per project) go to billing admins. Open Billing, Reports, filter by the project and group by SKU. Normal cost is near zero (scale to zero, max 1 instance, free Gemini quota). If it is not: check Cloud Run request count and logs for the service for loops or abuse (IAP should keep outsiders out), Artifact Registry and bucket sizes, and a Gemini key attached to a billed project. To stop spend quickly, disable the key (`gcloud secrets versions disable ...`, 10.4) and, if Cloud Run itself is the source, remove the IAP accessor with `gcloud iap web remove-iam-policy-binding` (same flags as 10.4) until the cause is fixed. **Removing the IAP accessor locks the owner out** of the app and makes `terraform plan` show drift until it is restored with the add command of 10.4 (or a Terraform apply). To change the budget, change `budget_amount` or `budget_currency` in `infra/bootstrap` and re-apply as the owner. The cap on model calls per UTC day is the `ask_daily_limit` variable (default 200, shared by Ask and evaluation; set it through `DEV_TF_EXTRA_VARS`). There are no monetary limits in the counters.

### 10.6 Gemini quota and `busy`

The generation models and, with the Gemini backend, the embedding model are on the free tier; with the OpenRouter backend the embedding model is paid (ADR-010). When the primary model is out of quota, rate limited, failing or timing out, the app falls back automatically to the fallback model (ADR-007). When both are unavailable, `POST /api/ask` answers 503 `busy` with `Retry-After` and the UI asks the owner to try later; no operator action. Quota resets at midnight Pacific (08:00 UTC in winter, 07:00 UTC in summer; the code assumes 08:00) and the reported retry-after is capped at 300 s (section 5). The exact `/api/ask` and entries responses are listed in 6.1. Ingest handles `busy` by waiting and resuming (section 5). Smoke treats `busy` as a warning. Persistent `busy`, or Google enforcing the EEA paid-only clause (T13), is solved by the paid switch:

1. **Paid Gemini API (no code, no re-ingest):** create a key in a billed project, add it as a new version of `gemini-api-key`, disable the old version, roll a revision (8.4). The 5 EUR budget then covers spend, and the data-use terms change; the owner decides.
3. **OpenRouter free models** (`model_backend = "openrouter"`, ADR-008, issue #55): generation and embeddings both go to OpenRouter. Steps: (a) add a version to the `openrouter-api-key` secret (`gcloud secrets versions add openrouter-api-key --data-file=- --project "$P"`, paste, Ctrl-D; Terraform creates only the container); (b) set the GitHub variable `<ENV>_TF_EXTRA_VARS` to a JSON object with `model_backend`, `primary_model_id`, `fallback_model_id` and `embedding_model_id`, for example `{"model_backend":"openrouter","primary_model_id":"nvidia/nemotron-3.5-super-vl:free","fallback_model_id":"baidu/ernie-5.5-flash-preview:free","embedding_model_id":"baai/bge-m3"}` (ADR-010: the free NVIDIA embedding models reject about 15 percent of chunks in content screening, so embeddings use a cheap paid model; if the retrieval check in ADR-010 fails, use `google/gemini-embedding-001`); (c) run Deploy dev, then re-ingest (section 5), because vectors from a different embedding model are not comparable and `/health` reports 503 `embedding_mismatch` until then. Embeddings are requested at 768 dimensions. The free generation providers may log the questions and retrieved passages, and the book text goes to the embedding providers behind OpenRouter (ADR-008, ADR-010 data use). Embeddings are paid (about 0.004 USD per full ingest): before the first ingest add a small balance and a credit limit on the OpenRouter key (owner action in OpenRouter); when the limit is reached embeddings fail with 402 and asks answer `busy` until the limit is raised. An embedding 422 `input rejected by content safety screening` means the provider screened a chunk: the whole batch fails, progress is saved and the run fails; with a paid model it is rare, so check the `embedding_model_id` is not a `:free` NVIDIA model, then re-run (the job log shows `ingest_embed_rejected status=<code> model=<id> batch=<n>`, then `ingest failed unexpectedly (Rejected)`). A withdrawn model answers 404 or 410: the log line `model_withdrawn` names the model id; change the model id variable and, for the embedding model, re-ingest.
2. **Vertex AI** (`model_backend = "vertex"`): not implemented yet; the gap is tracked in #40 (see the Vertex follow-up issue). `archibot/models.py` `from_env` accepts only `gemini_api` and `openrouter`, and `infra/app` grants no `roles/aiplatform.user`. It needs a code and Terraform change, Vertex model IDs and a re-ingest (ADR-007); raise it as a new issue.

### 10.7 Tuning retrieval (`ASK_MIN_SCORE`, `ASK_TOP_K`)

`POST /api/ask` keeps retrieved passages scoring at least `ASK_MIN_SCORE` (cosine, 0 to 1, default 0.30) and reads at most `ASK_TOP_K` (1 to 20, default 8). With nothing above the floor the answer is `no_passage` and no model is called. Invalid values stop the app at startup (the revision fails its probe; the log names the variable). The startup log line `ask_tuning` shows the values in force, and each ask logs `best` (top score) and `above` (passages over the floor), never text. During the trial: many `no_passage` with a `best` just under the floor means lower it; answers citing unrelated passages mean raise it. The values are Terraform inputs: set `ask_min_score` and `ask_top_k` (validated, defaults 0.30 and 8) in `env/$ENV.tfvars` and in `DEV_TF_EXTRA_VARS`/`PROD_TF_EXTRA_VARS` (keep both identical), then apply (CI does on the next push). Do not edit the service environment by hand: Terraform ignores the service env after creation (ADR-009), so the change takes effect on the next Deploy dev run (every `development` merge, or `gh workflow run deploy-dev.yml --ref development`), which rolls it onto the candidate and overwrites hand edits; the `env-matches` gate shows any difference. An empty value is treated as unset. The `archibot.*` loggers write INFO lines to stderr (Cloud Logging), so `ask_tuning` appears at startup and `ask best=... above=...` on each ask.

### 10.8 Evaluation worker, queue and alerts (issue #101, evaluation ADR-012)

What exists per environment (`infra/app/worker.tf`): Cloud Run service `archivist-worker` (no IAP, ingress internal only, min 0 and max 1 instance, own account `archivist-worker`), Cloud Tasks queue `archivist-evaluation` (one dispatch at a time), account `archivist-tasks` (the queue's OIDC identity and the worker's **only** `roles/run.invoker` member), `roles/cloudtasks.enqueuer` on the queue for the worker and the API runtime accounts, `roles/datastore.user` (default database only) for the worker and, for the pin registry (#93), the ingest job, the notification channel (email to `owner_email`), the log metric `evaluation_worker_heartbeat` and the alert policy "Evaluation worker heartbeat stale".

**Timing contract (the lease is not renewed).** The engine takes a 600 s lease per stage (`archibot.engine.LEASE_TTL_S`) and does not renew it during a provider call. Therefore: Cloud Run request timeout (`worker_request_timeout_seconds`, 540) < lease TTL (`evaluation_lease_ttl_seconds`, 600) < Cloud Tasks minimum retry spacing (`tasks_retry_min_backoff_seconds`, 660). A request that outlived the lease could lose its result as `uncertain_attempt`; a retry that arrived early would only get a 503 while the lease is live. Terraform refuses a plan that breaks the order (`terraform_data.worker_timing`), and `tests/test_infra_worker_contract.py` fails when the variable differs from `LEASE_TTL_S`. The Cloud Tasks per-task dispatch deadline is set by the sender, not the queue: `archibot/cloudtasks.py` sets `dispatchDeadline` to 570 s on every task (above the 540 s Cloud Run timeout, below the 600 s lease; `tests/test_worker_app.py` checks the window). The Cloud Run timeout still ends every attempt first.

Settings: `evaluation_daily_limit` (150) is the evaluation share of `ask_daily_limit` (200) and must not exceed it; it reaches the API and the worker as `EVALUATION_DAILY_LIMIT`. Set variables through the tfvars or `<ENV>_TF_EXTRA_VARS`.

**Stale heartbeat alert.** The worker writes `evaluation_worker/heartbeat` (Firestore) on every reconciliation, and the reconciliation task reschedules its successor every 5 minutes, unconditionally, once any run was dispatched (`Engine.reconcile` calls `_ensure_reconciler` first; it does not stop when no run is active, so the heartbeat metric keeps reporting and idleness cannot raise the alert). The metric counts reconciliations that answered 204 in the Cloud Run request log; no successful reconciliation for `heartbeat_stale_minutes` (20) sends the alert email. Unverified: the expectation that an environment that never dispatched a run raises no alert rests on Cloud Monitoring not evaluating an absence condition for a metric that has never reported; confirm it on the first dev apply (watch the policy for 30 minutes before the first run). When it fires:

```sh
gcloud tasks queues describe archivist-evaluation --location "$REGION" --project "$P"      # state RUNNING, not PAUSED
gcloud tasks list --queue archivist-evaluation --location "$REGION" --project "$P" --limit 10
gcloud logging read 'resource.type="cloud_run_revision" AND resource.labels.service_name="archivist-worker" AND severity>=WARNING' --project "$P" --limit 20 --freshness 2h
```

Check the heartbeat document in the Firestore console (`evaluation_worker/heartbeat`, field `at`). If the queue holds no reconciliation task, any dispatch of a run (starting, resuming or retrying a run in the app) schedules the next reconciliation again; if the worker answers 403 the invoker or audience is wrong (below); 503 `stage_error`/`reconcile_error` lines name only an exception type. Pause the run in the app while diagnosing; a paused run is never dispatched.

**Denied-call and privacy verification** (also run by the `worker` job of both deploy workflows against the candidate): `python3 scripts/deploy_worker.py private <service.json>` (internal ingress, no IAP, min 0, max 1, timeout below the lease), `invokers <policy.json> archivist-tasks@<project>.iam.gserviceaccount.com` (exactly one invoker, no `allUsers`/`allAuthenticatedUsers`), `command <revision.json>` (`uvicorn --factory archibot.worker_app:create_app`), and `denied <url>` (no token, and the deployer's ID token for the worker audience: both must be 401, 403 or 404; the worker's internal ingress answers outside callers 404). Manually: `gcloud run services get-iam-policy archivist-worker --region "$REGION" --project "$P"` lists only the tasks account.

**Rollout and rollback.** `deploy-dev.yml`/`deploy-prod.yml` job `worker` runs after the API shift: it pins traffic to the serving worker revision, deploys the image digest as a no-traffic candidate with the worker command, runs the checks above, then shifts traffic. A failure at any step rolls the worker back to its previous revision (if it was shifted) and the API to `needs.deploy.outputs.previous_revision`, and in dev removes the `verified-<sha>` image tag so the image is not promoted. Manual: `gcloud run services update-traffic archivist-worker --region "$REGION" --project "$P" --to-revisions=<previous>=100` and section 8.1 for the API. Queued work is not lost by a worker rollback: tasks retry, and the engine reconciles leases and unsent intents. The `deploy` job has already moved the ingest job to the new image, and the `worker` job's rollback restores only the worker and the API traffic, so after a worker-only failure the API and the ingest job can run different images; restore the ingest job by hand to the previous digest (section 8.2: `gcloud run jobs update "$JOB" --image "$REPO@<previous-digest>"`) so they match.

**Scale to zero (configuration, not idle behaviour).** The service is configured min 0, max 1, so it needs no always-on instance and a fresh environment has none until the first task. After the first run was dispatched, the 5-minute reconciliation chain (above) sends a request every 5 minutes, and Cloud Run normally keeps an instance resident for some minutes after a request, so expect the worker to be warm most of the time rather than at zero instances. Cost stays low because billing is per request (CPU is only allocated during requests), but do not use `instance_count` of 0 as a health or idle check. Record the observed `run.googleapis.com/container/instance_count` over a day after the first deploy; it is not measured yet. The deploy-time check (`scripts/deploy_worker.py private`) verifies the configuration (min 0, max 1), not the idle instance count.

**Recovery.** Pause or cancel from the app first. A paused queue: `gcloud tasks queues resume archivist-evaluation --location "$REGION" --project "$P"`. Do not purge the queue by hand: unsent intents and tasks that never ran are re-created by the engine's reconciliation (deterministic task names), but a purge discards the wake-ups of quota waits until then. `uncertain_attempt` items are retried from the app (never automatically). Quota waits are normal states, not failures (10.6). Terraform state, locks and IAM recovery are in 10.3.

### 10.9 Verifying the evaluation workflow (issue #102)

**Offline suite (no live model, no GCP).** `tests/integration/` drives the whole feature the way production does: the owner API over HTTP starts and controls runs, every queued task is delivered to the private worker app over HTTP, and the real engine, scoring, quota counters, run store and pin registry do the work. Only the model transport (scripted) and the queue (an in-memory recorder) are fake. Each test runs on the in-memory stores and again on the Firestore emulator (isolated project) when `FIRESTORE_EMULATOR_HOST` is set. `tests/e2e/test_integrated_workflow.py` is the Chromium journey (all 70 questions from the UI, pause and resume, quota wait, the report and a near-miss review, axe on each state). Run them exactly as CI does:

```sh
export FIRESTORE_EMULATOR_HOST=127.0.0.1:8080      # docker run -p 8080:8080 ...cloud-sdk:emulators gcloud emulators firestore start --host-port=0.0.0.0:8080
uv run pytest tests/integration                     # about 50 s with the emulator, 7 s without
npm --prefix web run build
uv run --frozen --with-requirements tests/e2e/requirements.txt pytest tests/e2e --browser chromium   # or --browser-channel chrome with an installed Chrome
```

The suite proves, with counts and states rather than timing: all 70 questions through answer, judge, score and report with one answer and one judge attempt each and 140 counted calls; the rubric reaches the judge only; replaying every task repeats nothing; the 200/150/50 shared counters with Ask; a wait at 150 evaluation calls that resumes after 00:00 UTC without repeating any stage and without calls before then; settings and model selection, the paid opt-in and a free-only fallback with a judge that differs from the answerer; pause, resume, cancel, retry of the failed stage only; a crash after a call started (flagged `uncertain_attempt`, never repeated, explicit retry only) and before any call (redispatched); a pinned index surviving cleanup and rotation until its run is deleted; owner-only access and cross-owner denial for every owner route and the worker; review overrides with ETag conflicts; and the 79.9999999 near miss shown as 80.0 beside Fail.

**What only a deployed development environment can show.** Cloud Tasks delivering to the internal-only worker with an OIDC token, the worker's instance count, the heartbeat alert, IAM denials and quota wake-up against real time are properties of GCP, not of the code, and are not proven by the suite or by CI (the CI `plan-dev` check also fails at the Google authentication step, a repository-wide workload identity problem that is not part of this change). After the epic merges and the Deploy dev run for the merge commit is green, tick each item and link the evidence in the epic:

1. Deploy dev: the `worker` job passed (candidate, checks, shift). Record the run URL, image digest and the worker revision.
2. Configuration: `gcloud run services describe archivist-worker --region "$REGION" --project "$P" --format='value(spec.template.metadata.annotations)'` shows ingress `internal`, min 0, max 1; `gcloud run services get-iam-policy archivist-worker --region "$REGION" --project "$P"` lists only `archivist-tasks@`; `gcloud tasks queues describe archivist-evaluation --location "$REGION" --project "$P"` is RUNNING with one concurrent dispatch.
3. Denied calls: `python3 scripts/deploy_worker.py denied <worker url>` (no token and the deployer's token must be 401, 403 or 404); an anonymous request to the API URL is refused by IAP; a signed-in non-owner is refused by IAP (and `/api/evaluations` answers 403 to any principal that is not the single owner).
4. Cloud Tasks reaches the private worker: the owner starts a one-question run (the only step that calls a live model: two calls). The Cloud Run request log of `archivist-worker` shows `POST /internal/evaluation-stage` answered 204 for the task, and then `POST /internal/evaluation-reconcile` answered 204 about every 5 minutes (a 403 means the invoker or audience is wrong, 10.8). The run finishes and the report opens.
5. Heartbeat: the Firestore document `evaluation_worker/heartbeat` (`at`) is less than 10 minutes old; the policy "Evaluation worker heartbeat stale" exists; watch it for 30 minutes before the first run and confirm an environment that never dispatched raises no alert (an open item in 10.8). Optional drill: pause the queue for more than `heartbeat_stale_minutes` (20), confirm the email, resume the queue (`gcloud tasks queues resume ...`).
6. Scale: record `run.googleapis.com/container/instance_count` for `archivist-worker` over one day (Cloud Monitoring metrics explorer). Expect an instance resident most of the time after the first run (10.8), at most one.
7. Quota wake-up: with the allowance used (or a temporary lower `evaluation_daily_limit` through the tfvars, reverted after) a run shows "Waiting for quota reset" and continues by itself after 00:00 UTC without a second answer or judge attempt for any question. Record the run and the two UTC days' counter documents (Firestore `usage_counters/<YYYY-MM-DD>`: `total`, `evaluation`, `interactive`).
8. Pinned index: while a run is kept in history, the Firestore document `evaluation_index_pins/<index version>` of its index exists and names the run. Index cleanup runs after each successful ingest and keeps the newest 3 versions (`RETAIN_VERSIONS`), so the pinned version is proven only when a later ingest has pushed it out of that window: then it is still present under `gs://$BUCKET/index/` and the `ingest done ... pruned=` log line does not count it. After the run is deleted in the app, the next ingest prunes it. The ingest job's `roles/datastore.user` (Terraform since #101) is a precondition: without it pruning is skipped and every index stays. Treat this item as open until a real re-ingest has been observed.
9. Ask regression: ask a question while the run is active and after it ends; both answer and the 50 calls reserved for Ask remain (Ask returns 429 only after 200 shared calls).
10. Rollback readiness: confirm 10.8 (rollout and rollback) names the previous worker revision and API revision for this deploy.

The owner runs the live 70-question bank after this checklist; no live evaluation is part of the automated checks.

## 11. Emergency hotfix

Follow `docs/operating-guide.md`, section "Defects and emergencies": branch from `main` in a dedicated worktree, smallest fix plus regression test, PR into `main`, required checks and QA, exact-head human production decision, deploy and verify with the documented rollback (section 8), then a linked follow-up PR into `development` with its own merge decision and checks.

Deploying the merged hotfix (the promotion path cannot: the hotfix head has no dev image). The push-triggered `deploy-prod` run that follows the hotfix merge into `main` fails by design (squash or rebase has no `HEAD^2`; a merge commit has no `verified-<sha>` dev image, so the lookup fails): that red run is expected and applies nothing; use the dispatch below.

1. Merge the hotfix PR into `main` after the exact-head human production decision. Note the hotfix commit SHA (full 40 characters; the merge commit or the last commit of a rebase merge, any commit that is an ancestor of `main`'s HEAD and contains the fix).
2. Run the workflow: `gh workflow run deploy-prod.yml --ref main -f hotfix_commit=<40-hex sha>` (Actions, Deploy prod, Run workflow, branch `main`). Any other branch skips the job; a SHA that is not 40 lowercase hex characters or not an ancestor of `main` fails before any GCP step.
3. The run skips `HEAD^2` and the dev lookup, then applies the same plan with destroy guard, builds that commit once into the prod registry (same build command as deploy-dev), and runs the pin, no-traffic candidate, IAP smoke, shift and rollback as for a promotion. The job summary records the hotfix commit and the image digest; keep it as the verification record. A failing smoke moves no traffic; roll back after a shift as in 8.1.
4. Open the linked follow-up PR into `development` and merge it. Until `development` contains the hotfix, promotions fail the tree check of section 9 (`main` holds changes development lacks); after the merge wait for its dev deploy before the next promotion.

## 12. SAD failure handling to runbook procedure

| SAD failure handling | Procedure |
| --- | --- |
| Smoke fails on the candidate | Section 7: no traffic moved; read the job summary; failing revision kept for diagnosis; defect triage |
| Fault found after traffic moved | 8.1 (and 8.2 for an image), then a fix or hotfix PR (section 11) |
| Bad index | 8.3, then 8.4 |
| Primary model unavailable or out of quota | 10.6 (automatic fallback; paid switch when persistent) |
| IAP misconfiguration locks the owner out | 10.4, IAP lockout |
| Saved entries lost or deleted | 10.1 (export before risky changes; no other recovery) |
| Schema migration | None in this design; entries carry `schema_version: 1` so a later change can migrate in place |
| Infrastructure failure, failed apply, stuck lock, corrupt state, lost WIF or IAP configuration | 10.3 |
| First-deploy 503 | Section 4, step 5 and section 5 |
| Evaluation worker stalled, stale heartbeat alert, queue or invoker fault | 10.8 |
| Verify the evaluation workflow offline or on the deployed development environment | 10.9 |
| Worker rollout fails or must be rolled back | 10.8 (rollout and rollback) |
| Budget alert | 10.5 |
| Leaked or lost secret | 10.4 |

## 13. Known first-run risks (verified by #24)

Items that nothing in the repository can prove until a real run on dev:

1. The `google-github-actions/auth` ID token with the OAuth client ID as audience is accepted by IAP for the `deployer` service account, and candidate tag URLs (`cand-<sha7>---...`) are reachable through IAP (ADR-006, `deploy-dev.yml`).
2. The first-deploy exception: serving revision on the placeholder image, `/health` 503 and `not_ready` accepted once, strict afterwards.
3. Native IAP on the Cloud Run service with `google_iap_settings` and the custom OAuth client (redirect URI step in section 1, step 5); the IAP service agent exists before the invoker binding is applied.
4. API enablement order in a brand-new project (section 1, step 2) and the `archivistPlannerExtra` re-apply for projects bootstrapped earlier.
5. Drift check exit 0 after apply, and after a label-created revision (8.4).
6. The `gcloud run jobs execute --args="--edition=..."` quoting with spaces, and the log line format of section 5.
7. Firestore export permission on the corpus bucket and the import (10.1); the `gcloud iap web ... binding` flags (10.4).
8. Free-tier embedding quota for a full book: how often ingest waits or needs a resume (section 5).
9. `/health` (section 6.1) and the app loading `index/current` on a new revision (issue #14) are unproven until an image containing them is deployed; the `/api/ask` and `/api/entries` behaviours are described in 6.1.
10. `deploy-prod.yml` (issue #22 merged; hotfix path, tree check and verified tag from issue #43) has only static and stub-binary checks; its live behaviour (digest copy with `--prefer-index=false`, `HEAD^2` resolution, `verified-<sha>` lookup and `gcloud artifacts docker tags add`, the hotfix build from a worktree, prod smoke, `prod` environment protection) is proven at the first production promotion or hotfix, which belongs to the later release.
11. The env roll of ADR-009 (`--env-vars-file` together with `--set-secrets` in one `gcloud run deploy`, `terraform output` readable by the deployer SA, no Cloud Run 409, drift 0 after apply, `env-matches` against the real revision JSON) has unit, workflow-structure and `terraform test` coverage only; it is proven by the first Deploy dev run after the #58 change merges and, for prod, at its first promotion.
12. Accepted risks: EEA paid-only clause (T13) and the IAP OAuth client secret in Terraform state (T12).
13. The evaluation worker rollout (issue #101) is unproven until the first Deploy dev run after the epic merges: the owner must first re-apply `infra/bootstrap` (new deployer roles `roles/cloudtasks.queueAdmin` (queue create, update, delete and queue IAM, no task-level permission; chosen over `roles/cloudtasks.admin` by the owner; the exact permission list could not be read from the role documentation here, so confirm the first dev plan and apply need nothing more), `roles/logging.configWriter`, `roles/monitoring.alertPolicyEditor`, `roles/monitoring.notificationChannelEditor` and the planner permission `cloudtasks.queues.getIamPolicy`); Cloud Tasks must be able to call the internal-only worker URL (documented to work for same-project Cloud Tasks; verify with the first reconciliation answering 204 in the worker request log); the `evaluation_worker_heartbeat` log metric needs the first reconciliation before the absence alert can fire; the first apply creates the worker service with the placeholder image and the API revision shifts before the `worker` job rolls the worker out, so tasks dispatched in that window reach the placeholder or an older worker, fail and retry (queue retry from 660 s, 10 attempts) and the 5-minute reconciliation re-sends tasks that never ran; start no evaluation run until the `worker` job of the first Deploy dev run has finished; the `worker` job checks (`scripts/deploy_worker.py`) and the ID token for the worker audience are exercised only by that run. The post-merge verification checklist for these items is 10.9.

## 14. Verified against

Commit `bfb6ce9` (tip of `epic/5`) unless stated; sections 9, 11 and 13 item 10 were updated against `epic/5` at 5461f50 plus the issue #43 PR; sections 4, 6.1, 8.4, 10.6, 10.7 and 13 item 9 against the issue #47 change (`archibot/api.py`, `archibot/answer.py`, `archibot/entries.py`, `infra/app/variables.tf`).

| Runbook item | Source |
| --- | --- |
| Bootstrap steps, outputs, state migration, planner role | `README.md` lines 19 to 41; `infra/bootstrap/main.tf` (apis, state bucket, WIF, deployer, planner, custom role, budget); `infra/bootstrap/outputs.tf` |
| Bootstrap variables and tfvars | `infra/bootstrap/variables.tf`; `infra/bootstrap/env/*.tfvars.example` |
| Staged apply, `secrets_ready`, `iap_oauth_client_id`, `prod_deployer_email`, defaults | `README.md` lines 43 to 55; `infra/app/variables.tf`; `infra/app/env/*.tfvars.example`, `env/*.backend.hcl` |
| Resource names (service, job, secrets, bucket, Firestore, protection) | `infra/app/main.tf` lines 18 to 20, 94 to 146, 149 to 169, 241 to 438 |
| Bucket lifecycle (30 days noncurrent, 3 newer versions) | `infra/app/main.tf` lines 102 to 124 |
| Repository variables and skip behaviour | `.github/workflows/deploy-dev.yml` lines 36 to 72; `.github/workflows/terraform-plan.yml`; `README.md` lines 61 to 89; `scripts/deploy_dev.py` (`REQUIRED_VARS`, `check-config`) |
| Deploy order, `--no-traffic --tag cand-<sha7>`, traffic, job image, rollback, summary | `.github/workflows/deploy-dev.yml` lines 89 to 245; image repository path line 132 |
| Smoke checks and first-deploy exception | `scripts/deploy_dev.py` (`check_healthz`, `check_ask`, `smoke`) |
| Ingest command, `--edition`, `--pdf`, exit codes, log line, resume, Busy, prune, 3 versions | `archibot/ingest.py` (`main` 323 to 349, `run` 235 to 320, `embed_with_resume` 174 to 216, `prune` 219 to 232); `archibot/index.py` (`CURRENT`, `RETAIN_VERSIONS`) |
| Job env vars and secret wiring | `infra/app/main.tf` lines 29 to 35, 400 to 420; `archibot/models.py` `from_env` |
| Paid switch, Vertex not implemented | `docs/architecture/adr/ADR-007-free-gemini-api-primary-and-fallback.md`; `archibot/models.py` `from_env` |
| Failure handling, recovery, A2 gate | `docs/architecture/sad-archibot.md` (Deployment and operations, Terraform for cloud, Test strategy row AC-015); BRD log row A2 |
| Hotfix | `docs/operating-guide.md`, Defects and emergencies |
| `/health` fields and reasons, index loaded once at startup (section 6.1) | `epic/5` at 9ca8fbf (merge 7770feb): `archibot/api.py` healthz, `archibot/index.py` `IndexState`, `load_state` |
| Production promotion detail | `.github/workflows/deploy-prod.yml` on `epic/5` at 9ca8fbf (variable names lines 46 to 56, `HEAD^2` step, configuration check); SAD CI and delivery |
| Hotfix dispatch, `HEAD^{tree}` check, third parent, `verified-<sha>` tag and lookup (sections 9 and 11) | issue #43 PR: `.github/workflows/deploy-prod.yml` (`hotfix_commit` input, steps `dev`, `hotfixcheck`, `devdigest`, `hotfix`), `.github/workflows/deploy-dev.yml` (steps `verified`, `job`), `scripts/deploy_prod.py` (`dev_commit`, `hotfix_commit`) |
| Gemini quota reset 08:00 UTC and 300 s cap | `archibot/models.py` (`RETRY_AFTER_CAP_S`, reset at 08:00 UTC); on `epic/5` |
| Vertex gap | `archibot/models.py` `from_env`; follow-up issue #40 |
| Dev identity cutover through the Bootstrap apply workflow (section 2.1) | `docs/architecture/bootstrap-apply-design.md` sections 2.2 to 3, 5, 6, 7; `docs/architecture/adr/ADR-012-bootstrap-apply-from-github-actions.md`; `.github/workflows/bootstrap-apply.yml` at the merge commit of PR #150 into `development`, recorded on issue #126 as the implementation merge SHA, and the registration stub on `main` with blob ID `9398e91b4a6224305e4cfc8fb9e031f90e08238b` (inputs `stage`, `expected_commit`; jobs `preflight`, `plan`, `apply`; environment `bootstrap-dev`; secrets `BOOTSTRAP_SA_KEY`, `BOOTSTRAP_BILLING_ACCOUNT_ID`); `infra/bootstrap/workflow/dev.vars.json`. Not exercised against real GCP (issue #138). |
| Not verifiable offline | The `(live run #24)` items and section 13 |
