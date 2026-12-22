# Archibot

Canonical GitHub repository: [issacamara/archibot](https://github.com/issacamara/archibot).

## Project status

Archibot is a grounded DAMA-DMBOK2 study assistant: a single FastAPI service that answers from one book (ingested from a PDF into an in-memory index), cites chapter, section and printed page, and keeps saved entries in Firestore, behind IAP, on Cloud Run (ADR-001 to ADR-007). The code, Terraform and delivery workflows are implemented on the `epic/5` branch (epic #5, PR #46 into `development`) and are not yet promoted: nothing is deployed until the owner completes the live run (#24). The selected deployment target is **gcp** for both development and production. The repository is **public**.

## Factory source

The factory revision is `a0b00b49b3438a60741c8563c424a0982c2e6a67`. The agents, skills, operating guide and artifact templates are included in this project. Codex subagent roles are registered in `.codex/config.toml`; trust the project in Codex, then ask it to delegate to a named role such as `sf-intake-agent`. Claude Code loads the same instructions through `CLAUDE.md` and offers the roles as subagents from `.claude/agents/`. A revision of UNSET requires regeneration with the actual source commit before setup is complete. Update the included files through a reviewed change when adopting a newer factory revision.

## Project layout

| Path | Content |
| --- | --- |
| `archivist/` | Python service: `api.py` (FastAPI app, guards, error envelope), `answer.py` (retrieval, prompt, grounded answer), `models.py` (Gemini client with fallback and backoff), `index.py` (index loader and retriever), `ingest.py` (PDF to index job, `python -m archivist.ingest`), `entries.py` (saved entries on Firestore), `citations.py` |
| `web/` | React and Vite UI (`web/src`), served by the service from `web/dist`; `web/src/api/schema.d.ts` is generated from the contract |
| `tests/` | pytest suites per module, `tests/e2e` (Chromium and accessibility, run explicitly) and deploy script tests |
| `infra/bootstrap`, `infra/app` | Terraform: per-project bootstrap (state, WIF, budget) and the workload (Cloud Run, bucket, Firestore, secrets) |
| `scripts/`, `.github/` | Factory and deploy tooling, CI and deploy workflows |
| `docs/` | `requirements` (BRD), `ux`, `architecture` (SAD, `adr/`, `contracts/openapi.yaml`, diagrams), `operations/runbook-archivist.md` |
| `Dockerfile` | Multi-stage image for the Cloud Run service and the ingest job |

The selected deploy guidance is in `deploy/gcp/README.md`. GitHub issue, PR and workflow guidance is under `.github`. Linked GitHub records carry approvals, planning and delivery evidence.

## Run, test and ingest

Python 3.12 with `uv`, Node as in `web/.nvmrc`, Docker for the emulator.

```sh
uv sync --frozen                                  # runtime and dev dependencies (uv.lock)
uv run ruff check . && uv run ruff format --check .
# Firestore emulator for the entries tests (CI starts the same image):
docker run -d --name firestore -p 8080:8080 gcr.io/google.com/cloudsdktool/google-cloud-cli:emulators \
  gcloud emulators firestore start --host-port=0.0.0.0:8080
FIRESTORE_EMULATOR_HOST=127.0.0.1:8080 uv run pytest
npm --prefix web ci && npm --prefix web test -- --run && npm --prefix web run build
npm --prefix web run gen:api                      # regenerate web/src/api/schema.d.ts, then git diff must be clean
```

Run the app (needs a corpus bucket with an index; without one `/health` answers 503 `no_index`): set `ALLOWED_PRINCIPALS`, `CORPUS_BUCKET`, `EMBEDDING_MODEL_ID`, `PRIMARY_MODEL_ID`, `FALLBACK_MODEL_ID`, `GEMINI_API_KEY` (plus optional `ASK_DAILY_LIMIT`, `ASK_MIN_SCORE`, `ASK_TOP_K`, `STATIC_DIR`, `GOOGLE_CLOUD_PROJECT`) and start `uv run uvicorn --factory archivist.api:create_app --port 8080 --no-access-log`. Requests need the IAP header `X-Goog-Authenticated-User-Email: accounts.google.com:<allowed principal>`. The app logs metadata only (INFO for `archivist.*`: `ask_tuning`, per-ask `best`, `above`, `cited`, index load), never questions, answers or passages.

Ingest (the only PDF under `source/` of the corpus bucket, or choose one with `--pdf`): `python -m archivist.ingest --edition "<edition and printing>"` with `CORPUS_BUCKET`, `GEMINI_API_KEY`, `PRIMARY_MODEL_ID`, `FALLBACK_MODEL_ID` and `EMBEDDING_MODEL_ID` set; in the cloud it runs as the `archivist-ingest` job (runbook section 5). Build the image with `docker build -t archivist:local .`; CI then imports every module and translates real provider errors inside it.

## Bootstrap infrastructure (owner apply steps)

`infra/bootstrap` creates, once per GCP project, the Terraform state bucket (`<project>-tfstate`), the GitHub OIDC Workload Identity provider (restricted to the numeric IDs of the Archibot repository and its owner), the `deployer` and `planner` service accounts, the required APIs and the monthly budget alert (5 EUR, alerts at 50, 90 and 100 percent actual and 100 percent forecast). Agents never apply it; the owner does, with their own credentials (ADR-005).

Prerequisites: the project exists with billing linked, and your account can administer the project and the billing account. The budget currency must equal the billing account currency.

```sh
gcloud auth application-default login
cd infra/bootstrap
cp env/dev.tfvars.example env/dev.tfvars   # set billing_account_id and verify the GitHub IDs; use prod.tfvars.example for prod
terraform init
terraform plan  -var-file=env/dev.tfvars
terraform apply -var-file=env/dev.tfvars
terraform output
```

`env/*.tfvars` is for local use only; keep real values out of Git. The single committed exception is the non-secret `infra/bootstrap/workflow/dev.vars.json` (`*.tfvars` stays ignored and `env/*.tfvars` stays local); it is passed explicitly with `-var-file` and is never auto-loaded. Use one working directory (or `-state=<file>`) per environment because the first apply keeps state locally; this local-state path stays valid and no backend block is committed. For the dev identity cutover (`docs/architecture/adr/ADR-012-bootstrap-apply-from-github-actions.md`, amended by `docs/architecture/adr/ADR-013-bootstrap-apply-registration-stub-on-main.md`) the owner can instead run the manually dispatched, approval-gated workflow `.github/workflows/bootstrap-apply.yml`, which writes the backend override (`<project>-tfstate`, prefix `bootstrap`) at run time after the owner has uploaded the local state once; the owner steps are in section 2.1, "Dev identity cutover through the Bootstrap apply workflow (`bootstrap-dev`)", of `docs/operations/runbook-archivist.md`. GitHub registers a `workflow_dispatch` workflow only from the default branch (`main`), so the workflow can be dispatched (`gh workflow run bootstrap-apply.yml --ref development`) only after an inert registration stub of the same name and inputs has been delivered to `main` by a separately approved pull request (ADR-013, `docs/architecture/bootstrap-apply-design.md` section 12). The stub only fails; the run that matters is the copy on `development`. After the dev cutover the remote object `gs://<project>-tfstate/bootstrap/default.tfstate` is the source of truth and the local state file is stale; never migrate or use it again for dev (only a first bootstrap of an environment without remote state, such as prod, may use the local path). To move local state into the bucket by hand, add `terraform { backend "gcs" { bucket = "<project>-tfstate" prefix = "bootstrap" } }` in a local override file and run `terraform init -migrate-state`.

The `planner` gets `roles/viewer` plus the project custom role `archivistPlannerExtra` with exactly five permissions (`storage.buckets.get`, `storage.buckets.getIamPolicy`, `iap.web.getIamPolicy`, `iap.webServices.getIamPolicy` and `cloudtasks.queues.getIamPolicy`), which `terraform plan` needs to refresh the corpus bucket, its IAM members and the IAP web Cloud Run IAM members and the evaluation queue IAM members in `infra/app` and which `roles/viewer` lacks. It has no secret, object-write or editor access. **Owners who applied bootstrap before this role existed must re-apply `infra/bootstrap` for each environment** (`terraform apply -var-file=env/<env>.tfvars`); until then the plan job fails at refresh with permission errors.

### Migrate an existing slug-based identity provider

Use the existing bootstrap state and environment tfvars. Verify the repository and owner IDs against GitHub and add the two numeric inputs from the matching example to the existing tfvars. Keep the original `github_repository` value for the first plan. Run these steps in the bootstrap directory with owner credentials:

1. Save a plan with `terraform plan -var-file=env/dev.tfvars -var='retain_legacy_github_bindings=true' -out=identity-add.tfplan`. Review that it updates the provider and adds the two ID-based members while preserving the existing IAM grants. Apply that reviewed plan only with `terraform apply identity-add.tfplan`.
2. After propagation, confirm the new members and the provider mappings are visible. Save a second plan with `terraform plan -var-file=env/dev.tfvars -var='retain_legacy_github_bindings=false' -out=identity-prune.tfplan`. Verify that this plan removes only the two legacy members and slug mappings, then apply it with `terraform apply identity-prune.tfplan`. Keep both plans and state backups private.
3. Before and after the rename, verify a new same-repository Terraform Plan run and deployer authentication. Once `verify-deployer-identity.yml` is on the default branch, dispatch **Verify deployer identity** with `dev` on `development` or `prod` on `main`. Require an executed and successful auth job. If the manual workflow is unavailable during initial development delivery, use the authentication step of a separately authorized normal development deployment as evidence. Apply the same two-stage migration to production only if it already has bootstrap state, substituting `env/prod.tfvars`. A first bootstrap uses only ID-based grants.

Outputs for `infra/app` and the workflows: `workload_identity_provider`, `deployer_service_account_email`, `planner_service_account_email`, `state_bucket`. The deployer is not granted `roles/iam.serviceAccountUser` project-wide; `infra/app` grants it on the service accounts it creates.

Static checks: `terraform fmt -check -recursive infra`, `terraform -chdir=infra/bootstrap init -backend=false && terraform -chdir=infra/bootstrap validate`, `tflint --chdir infra/bootstrap`, `trivy config infra/bootstrap`.

## App infrastructure (infra/app)

`infra/app` holds the workload resources for one environment (same code for dev and prod): project services, Artifact Registry, corpus bucket, Firestore, the `gemini-api-key` and `iap-oauth-client-secret` secret containers, runtime and ingest service accounts, the Cloud Run service with native IAP (`iap_enabled`, max 1 instance, concurrency 8), the IAP bindings, and the `archivist-ingest` job. CI applies it; agents never do (ADR-005). Select the environment with `-backend-config=env/<env>.backend.hcl` and `-var-file=env/<env>.tfvars` (copy the `.tfvars.example`; real tfvars stay out of Git).

Owner steps, in order:
1. Apply `infra/bootstrap` (it enables `cloudresourcemanager.googleapis.com`; if you plan before bootstrap finished, enable that API yourself first, Terraform needs it to read the project). Prod bootstrap must exist before the dev apply if you set `prod_deployer_email`.
2. First apply with `secrets_ready = false` (the default) and the placeholder image: this creates the secret containers, but the service and job carry no secret references and no IAP settings yet.
3. Add a version to `gemini-api-key` (or to `openrouter-api-key` with `model_backend = "openrouter"`, ADR-008, runbook 10.6); create the OAuth consent screen and IAP OAuth client and add its secret as a version of `iap-oauth-client-secret`.
4. Set `iap_oauth_client_id` and `secrets_ready = true` and apply again. Skipping step 3 and flipping the flag fails the plan because the secret version is missing.

Other settings: `owner_email` (required); the retrieval tuning variables `ask_min_score` (0 to 1, default 0.30) and `ask_top_k` (integer 1 to 20, default 8) are written to the service as `ASK_MIN_SCORE` and `ASK_TOP_K` (set them in the tfvars or `DEV_TF_EXTRA_VARS`; the service env is created by Terraform and then rolled by the next deploy from `terraform output service_runtime`, which overwrites a hand edit, ADR-009, runbook 10.7); `ask_daily_limit` (default 200); the evaluation worker settings `evaluation_daily_limit` (150, written as `EVALUATION_DAILY_LIMIT`), `evaluation_lease_ttl_seconds` (600, must equal the engine lease), `worker_request_timeout_seconds` (540), `tasks_retry_min_backoff_seconds` (660), `tasks_retry_max_backoff_seconds` (3600) and `heartbeat_stale_minutes` (20), see runbook 10.8 (after this change re-apply `infra/bootstrap` once: new deployer roles for Cloud Tasks, logging metrics and alert policies); Terraform also sets `GOOGLE_CLOUD_PROJECT` to the project id on the service, and `region` (default `europe-west1`) is passed by both deploy workflows from their `REGION` value, so change it in `deploy-dev.yml` and `deploy-prod.yml` together, not through `*_TF_EXTRA_VARS`; for dev set `prod_deployer_email` (`deployer@<prod project>.iam.gserviceaccount.com`) so the prod deployer can read the dev repository. If a first apply fails midway, fix the cause and re-run it; Terraform resumes from state.

Notes: the startup probe is TCP, with no HTTP liveness probe, because `/health` returns 503 until an index exists (SAD first-deploy exception); readiness of the index is checked by the deploy smoke test. The deployer gets `roles/iam.serviceAccountUser` only on the runtime and ingest accounts. The provider has no write-only argument for the IAP OAuth client secret, so that secret is stored in state (T12, private state bucket). `google-beta` is pinned alongside `google` (both `~> 7.30`) only for `google_project_service_identity`, which is beta-only. Static checks: `terraform fmt -check -recursive infra`, `terraform -chdir=infra/app init -backend=false && terraform -chdir=infra/app validate`, `tflint --chdir infra/app`, `trivy config infra/app`.

## Deploy dev workflow (`.github/workflows/deploy-dev.yml`)

Runs on `push` to `development` (and `workflow_dispatch`, which only does anything on that branch). One job federates to the dev project through Workload Identity as the `deployer` SA (the only job with `id-token: write`) and runs, in order: `terraform plan -out` of `infra/app` with a destroy guard (fails if the plan deletes or replaces the Firestore database or a storage bucket), `terraform apply` of that saved plan, a `plan -detailed-exitcode` drift check (must exit 0), `terraform output -json service_runtime`, build and push of `sha-<commit>` with the digest captured, `gcloud run deploy --image <repo>@<digest> --no-traffic --tag cand-<short-sha> --env-vars-file <file> --set-secrets <refs>` (`--clear-secrets` when none; the service env is ignored by Terraform after creation and rolled here, ADR-009), `scripts/deploy_dev.py env-matches` (the candidate's env must equal the output, fails before smoke and traffic), a smoke test of the candidate tag URL through IAP, and only then `update-traffic --to-revisions=<new>=100`, then the image gets a second tag `verified-<commit>` (`gcloud artifacts docker tags add`, same deployer permissions), and only then the same digest goes on the `archivist-ingest` job. Production promotes only images carrying the verified tag, so an image that failed the dev smoke or was rolled back (it keeps its build-time `sha-<commit>` tag) cannot be promoted; a failure of the tag step rolls traffic back before the job image changes, and the tag only means the revision passed smoke and shift (it is not removed if the job update fails afterwards). A failing smoke leaves traffic on the previous revision (it is pinned first); a failure while shifting rolls traffic back to it. The job summary and job outputs (`digest`, `revision`, `previous_revision`, `candidate_url`) are the evidence record for the deployment verification issue. Logic is in `scripts/deploy_dev.py`, tested by `tests/test_deploy_dev.py`.

Repository variables (Settings, Secrets and variables, Actions, Variables; same naming as the Terraform plan workflow; none is a secret). If a required one is unset the workflow skips with a warning and applies nothing:

| Variable | Value |
| --- | --- |
| `DEV_GCP_WIF_PROVIDER` | `workload_identity_provider` output of `infra/bootstrap` |
| `DEV_GCP_DEPLOYER_SA` | `deployer_service_account_email` output (this is the deployer, not the planner SA) |
| `DEV_GCP_PROJECT_ID` | dev project ID |
| `DEV_OWNER_EMAIL` | owner Google account (IAP accessor) |
| `DEV_IAP_OAUTH_CLIENT_ID` | IAP OAuth client ID (public); also the ID-token audience of the smoke test |
| `DEV_SECRETS_READY` | `true` after the secret versions exist (staged apply above); until then only `terraform apply` runs and image build, deploy and smoke are skipped with a warning |
| `DEV_TF_EXTRA_VARS` (optional) | JSON object of other non-secret `infra/app` variables, as for the plan workflow |

First deploy: decided from the image of the serving revision (`gcloud run revisions describe`), not the service template, so a retry after a failed first attempt is still treated as the first deploy; it holds while the serving image is outside our Artifact Registry repository, so the smoke test accepts `/health` 503 and `/api/ask` `not_ready` (documented SAD exception) and records it as a warning; every later deploy is strict. The smoke test never follows redirects (the ID token goes only to the candidate host): a redirect with the token is reported as an IAP rejection with the Location host only, and an unauthenticated request must be redirected to Google sign-in (T1; a 2xx fails the smoke test, any other answer is a warning). The image is built with `--provenance=false` so the metadata digest is the single image manifest digest. `/api/ask` `busy` is always a warning. The smoke ID token is issued to the deployer SA by the `google-github-actions/auth` ID-token mode with the OAuth client ID as audience; that mechanism and the IAP access of candidate tag URLs are confirmed only on the first real run (ADR-006). Manual rollback after a shift: `gcloud run services update-traffic archivist --region europe-west1 --to-revisions=<previous revision>=100` (the previous revision is in the job summary). Each deploy leaves a `cand-<sha7>` tag on the service; prune old ones with `gcloud run services update-traffic archivist --region europe-west1 --remove-tags=cand-<sha7>`. The `dev` GitHub environment is created on first run; add required reviewers there if a manual gate is wanted.

## Deploy prod workflow (`.github/workflows/deploy-prod.yml`)

Runs on `push` to `main` (the merged production promotion PR) and `workflow_dispatch`; the job only runs when `github.ref == 'refs/heads/main'`, the ref the prod deployer SA is bound to in `infra/bootstrap`. It promotes by copying a verified dev digest and never rebuilds on the promotion path; only the emergency hotfix path (below) builds, once, from the hotfix commit. The promotion PR must be merged with a merge commit (the one exception is the registration-stub PR of ADR-013, which is not a promotion and is **squash**-merged on purpose with `[skip ci]` in the merge message so that this workflow fails closed at step 2 or does not start): step 2 resolves the development commit as `HEAD^2` and the run fails before any GCP step on a squash, rebase or plain push, on a third parent (octopus merge), and when `HEAD^{tree}` differs from `HEAD^2^{tree}` (main holds changes development lacks, for example a hotfix not yet merged back into development: the error names both trees). Wait for the dev deploy of the exact development tip to finish (it adds `verified-<commit>`, which the lookup requires) before merging the promotion PR; if the lookup fails, wait or fix the dev deploy and re-run the workflow (`workflow_dispatch` on `main` with `hotfix_commit` empty re-runs the promotion of main's HEAD). One job federates to the prod project as the prod `deployer` SA (the only job with `id-token: write`) and runs: dev image lookup of `verified-<HEAD^2>` in the dev registry (an image that exists only as `sha-<HEAD^2>` is refused with a clear error; read-only, before anything is applied; the prod deployer reads it through the `prod_reader` grant that the dev apply creates once `prod_deployer_email` is in `DEV_TF_EXTRA_VARS`), `terraform plan -out` of `infra/app` with the same destroy guard as dev, apply of that saved plan, drift check, `docker buildx imagetools create` of that digest into the prod registry (the prod registry exists only after the apply) with `--prefer-index=false`, so a single-manifest image keeps its digest (deploy-dev builds with `--provenance=false`; without the flag buildx would wrap it in an index with a new digest and the identical-digest check would fail every run), and a check that the prod copy has the identical digest, then the dev sequence: pin traffic to the serving revision, `gcloud run deploy --image <prod repo>@<digest> --no-traffic --tag cand-<short-sha>` with the env from the prod `terraform output service_runtime` (ADR-009), the `env-matches` gate, IAP smoke of the candidate (same checks, same first-deploy 503 exception, same no-redirect token handling), traffic shift plus the same digest on `archivist-ingest`, rollback to the previous revision if the shift fails. **Emergency hotfix** (operating guide, runbook section 11): run the workflow with `workflow_dispatch` on `main` and `hotfix_commit` set to the full 40-character SHA of the hotfix commit already merged into `main` (any other branch skips the job; the SHA must be an ancestor of `main`'s HEAD, else nothing runs). `HEAD^2` and the dev lookup are skipped; after the same plan, destroy guard, apply of the saved plan and drift check, that commit is built once with the deploy-dev build command (`--provenance=false`, `BUILD_SHA`, from a separate worktree) straight into the prod registry, then the same pin, no-traffic candidate, IAP smoke, shift and rollback run. The summary records the hotfix commit and image digest. The hotfix must still be merged back into `development` (follow-up PR); until then promotions fail on the tree check. The job summary and outputs (`dev_commit`, `hotfix_commit`, `digest`, `revision`, `previous_revision`, `candidate_url`) are the release evidence. Logic is in `scripts/deploy_prod.py` (promotion helpers) and `scripts/deploy_dev.py` (shared guard, revision and smoke helpers), tested by `tests/test_deploy_prod.py` and `tests/test_deploy_prod_live.py`. No data is copied between environments: the owner uploads the PDF to the prod corpus bucket and runs the prod ingest job; `/health` is 503 until then (first-deploy exception).

Repository variables (none is a secret). If one required variable is unset the workflow skips with a warning after resolving `HEAD^2`, and applies nothing:

| Variable | Value |
| --- | --- |
| `PROD_GCP_WIF_PROVIDER` | `workload_identity_provider` output of `infra/bootstrap` for prod |
| `PROD_GCP_DEPLOYER_SA` | prod `deployer_service_account_email` output |
| `PROD_GCP_PROJECT_ID` | prod project ID |
| `PROD_OWNER_EMAIL` | owner Google account |
| `PROD_IAP_OAUTH_CLIENT_ID` | prod IAP OAuth client ID (public; the smoke ID-token audience) |
| `PROD_SECRETS_READY` | `true` after the prod secret versions exist; until then only `terraform apply` runs |
| `PROD_TF_EXTRA_VARS` (optional) | JSON object of other non-secret `infra/app` variables |
| `DEV_GCP_PROJECT_ID` | already set for the dev workflow; the project whose registry the digest is copied from |

Rollback and recovery: a failing smoke moves no traffic. After a shift, `gcloud run services update-traffic archivist --region europe-west1 --project <prod project> --to-revisions=<previous revision>=100` (previous revision is in the job summary), recorded in the release record. Only the first real production run can verify the IAP ID-token mechanism, the `gcloud artifacts docker images describe` output shape, the cross-project registry read and copy, and the `prod` GitHub environment creation. The `prod` environment is created unprotected on the first run: before it, create `prod` (Settings, Environments) with required reviewers and a deployment-branch rule limited to `main`, matching the prod WIF binding to `refs/heads/main` (the `dev` environment note above applies in the same way).

## Terraform plan on pull requests (`.github/workflows/terraform-plan.yml`)

A pull request into `development` or `epic/**` that touches `infra/**` gets `plan-dev`; a PR into `main` gets `plan-prod`. The job signs in through Workload Identity Federation as the read-only `planner` service account (`id-token: write` on the plan job only), runs `terraform plan -lock=false -input=false` for `infra/app`, and a separate `plan-comment` job (the only one with `pull-requests: write`) posts or updates one sticky comment (a failure before the plan, such as auth or init, also updates it with a FAILED notice) with add/change/destroy/replace counts, destroy and replace addresses highlighted, and a redacted plan truncated to 40000 characters. A failed plan fails the check. Fork PRs and untrusted triggers never get OIDC or variables: they print a notice only (`pull_request_target` is not used).

After applying `infra/bootstrap` for an environment, the owner sets these repository variables (Settings, Secrets and variables, Actions, Variables), with `DEV` or `PROD` as prefix. None is a secret.

| Variable | Value |
| --- | --- |
| `<ENV>_GCP_WIF_PROVIDER` | bootstrap output `workload_identity_provider` |
| `<ENV>_GCP_PLANNER_SA` | bootstrap output `planner_service_account_email` |
| `<ENV>_GCP_PROJECT_ID` | the project id, for example `dev-archibot` |
| `<ENV>_OWNER_EMAIL` | the `owner_email` used for the apply |
| `<ENV>_TF_EXTRA_VARS` (optional) | JSON object of other non-secret `infra/app` variables you set in the real tfvars (for example `{"prod_deployer_email":"deployer@prod-archibot.iam.gserviceaccount.com"}`), so the plan matches the applied state |

If a required variable is missing the job ends with a `SKIPPED` warning annotation and the sticky comment says so; no plan is claimed. The planner has no Secret Manager access, so speculative plans never read Secret Manager data: `secrets_ready` is forced to `false` and `iap_oauth_client_id` to empty (these keys in `TF_EXTRA_VARS` are overridden). Once `secrets_ready` is true in the applied state, the plan therefore shows two standing changes (`GEMINI_API_KEY` removed from the Cloud Run services and the ingest job), and `google_iap_settings.app` is listed as secrets-gated rather than counted as a destroy; the apply plan in the deploy workflow keeps all three. The IAP OAuth client secret remains in state (T12, accepted). `infra/bootstrap` is applied by the owner and is not planned in CI. The plan logic lives in `.github/scripts/terraform-plan.sh` and is tested offline with a fake terraform in `tests/test_terraform_plan_script.py`; the comment body redacts secrets and emails and neutralises code fences and `@` mentions.

Accepted risk (F5, T12): the planner has `roles/storage.objectViewer` on the state bucket and the state holds the IAP OAuth client secret, so code in a same-repository PR that reaches the OIDC plan job can read it. This is accepted for a single-owner repository; the repository is public, so the sticky plan comment is redacted and public, and the owner decision on that wording is tracked in the PR that introduced this change. Mitigations: fork PRs get no OIDC or variables, the WIF provider accepts only this repository, the plan job runs only for PRs into `development`, `epic/**` and `main`, and the owner reviews every PR, including changes to workflows and scripts, before merge.
