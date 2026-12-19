# ADR-009: Service environment rolled by the deploy workflow

## Identity and status

- ID: ADR-009-service-env-rolled-by-deploy
- Owner: sf-architect-agent (author); decision: repository owner at the architecture gate
- Status: Proposed (needs the human architecture decision on the PR head)
- Amends: [ADR-006](ADR-006-digest-promotion-verify-before-traffic.md) (extends "Terraform owns service shape and ignores image and traffic" to the container environment)
- Related: [SAD](../sad-archibot.md), issue #58, #55, #24, [ADR-005](ADR-005-terraform-projects-state-and-identity.md), [ADR-008](ADR-008-openrouter-free-models.md)

## Context

Deploy dev run 47515520559 failed in "Terraform apply (the saved plan)" with `Error 409: Revision named 'archivist-00012-mod' with different configuration already exists`. The job `archivist-ingest` applied; the service did not; traffic stayed on `archivist-00009-xay`.

Mechanism. `infra/app/main.tf` ignores `template[0].revision`, `template[0].containers[0].image`, `template[0].labels`, `client`, `client_version`, `traffic` and `launch_stage` on `google_cloud_run_v2_service.app`. `gcloud run deploy --no-traffic` (ADR-006) leaves the newest candidate name in the service template (`archivist-00012-mod`). With an ignored attribute Terraform plans the prior state value, so when the template has a real diff (new env) the update request carries the old revision name with new content, and Cloud Run rejects it. Plans without a template diff never sent an update, so it stayed hidden until the first env change (#55). The same failure would hit prod at its first config change.

Provider check (hashicorp/google 7.46.2, within the pinned `~> 7.30`; schema read with `terraform providers schema -json`): `template.revision` is `optional` and not `computed`. So removing it from `ignore_changes` makes Terraform plan `revision = "<name read from the API>" -> null` after every `gcloud` deploy, because gcloud names every candidate and the API returns that name. Drift check (`plan -detailed-exitcode`) would then exit 2 on every run, and each apply would itself create a Terraform revision with an auto name that the next read stores again. This was reasoned from the schema and from how the SDK diffs optional attributes; it was not run against live GCP.

## Decision

- Terraform no longer owns the service container environment after creation. Add `template[0].containers[0].env` to the service `ignore_changes` (covers both the plain and the secret-reference env blocks, which are one attribute). Creation still uses the Terraform values.
- Terraform keeps computing the environment. A new output `service_runtime` (non-sensitive: plain env map and, when `secrets_ready`, a map of env name to Secret Manager secret name with version `latest`) is the single source of values. The job's environment is unchanged and stays in Terraform.
- The workflow rolls the environment together with the image. The candidate step runs `terraform output -json service_runtime`, `scripts/deploy_dev.py` renders a YAML file for `--env-vars-file` (a file because `ALLOWED_PRINCIPALS` contains a comma) and the `--set-secrets` value (`--clear-secrets` when empty), and `gcloud run deploy --image <digest> --no-traffic --tag cand-<sha7> --env-vars-file ... --set-secrets ...`. Both flags replace the full set, so removed variables disappear.
- New gate before smoke: `scripts/deploy_dev.py env-matches` compares the candidate revision's env and secret references with `service_runtime` and fails the run before any traffic moves. This replaces the env part of the drift check, which Terraform can no longer see.
- Everything else is unchanged: apply never changes the service template for env, so no 409; traffic stays pinned on the serving revision during apply (pin step, then no-traffic deploy); drift check stays at 0; a config-only change now passes the same smoke and traffic-shift gates as an image change (ADR-006), instead of altering a template outside them.
- Prod: the same workflow step and script, run with the prod project's Terraform outputs. Prod still promotes the dev digest without rebuild (ADR-006); only the env comes from prod's Terraform.

## Alternatives and consequences

- Remove `template[0].revision` from `ignore_changes`: drift exit 2 after every deploy and a Terraform-created revision on every apply, per the provider check above. Rejected.
- Pin `template.revision` to a name Terraform computes: the workflow deploy renames the template each time, so the same permanent diff. Rejected.
- Ignore env and have no Terraform output (workflow hard-codes env): two sources of truth for model backend, secrets wiring and `ask_*`, and no review of values in the infra plan. Rejected; the output keeps one source.
- Pre-apply step that deploys a no-traffic revision matching the planned env so Terraform's update is idempotent: needs the planned values anyway, relies on the provider sending byte-identical config, and still leaves apply racing a revision. More moving parts than rolling env in the existing deploy. Rejected.
- Terraform-only update with `gcloud run services update --clear-revision-name` before apply: gcloud has no way to clear the template name. Not available.
- Consequences: an env change needs a Deploy dev run to take effect (every development merge is one); the plan no longer shows env diffs, the `env-matches` gate shows them; `terraform output` must be readable by the deployer SA (it already reads state). Known limit: other Terraform-managed template fields (service account, scaling, resources, startup probe) would still return the 409 if changed. They change rarely (max 1 instance is an invariant, #11 F7); when one needs to change, widen the same pattern (a follow-up ADR) rather than adding a one-off. The runbook records this and the manual recovery (a one-time `gcloud run deploy --no-traffic` with the target values, then re-run apply).

## Verification and approval

At implementation: unit tests in `tests/test_deploy_dev.py` for the env-file and secrets rendering (commas, quotes, empty secrets) and for `env-matches` (equal, missing, extra, different secret reference); a `terraform test` assertion for the `service_runtime` output with and without `secrets_ready`. Verification on dev (documents the acceptance criteria of #58): change one value (for example `ask_top_k`) through the extra vars, run Deploy dev; expect apply without 409, drift 0, `env-matches` pass, candidate carries the value, traffic unchanged until the shift and the serving revision afterwards the candidate. The flag combination (`--env-vars-file` with `--set-secrets` in one `gcloud run deploy`) and the output contents are confirmed on the first run. Rollback: smoke or `env-matches` failure moves no traffic; a later fault uses `update-traffic --to-revisions=<previous>=100` as in ADR-006, and the previous revision keeps its own env. Applicable decision: the human architecture decision on this PR head.
