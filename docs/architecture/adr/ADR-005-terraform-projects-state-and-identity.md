# ADR-005: Terraform projects, state and identity

## Identity and status

- ID: ADR-005-terraform-projects-state-and-identity
- Owner: sf-architect-agent (author); decision: repository owner at the architecture gate
- Status: Accepted. Bootstrap apply path amended by [ADR-012 (bootstrap)](ADR-012-bootstrap-apply-from-github-actions.md) (Proposed)
- Decided by owner in chat, 2026-12-01 (relayed to the architect): project IDs, region and 5 EUR budget
- Architecture gate: the human decision on the PR head, recorded on the architecture PR, applies to the whole set
- Related: [SAD](../sad-archivist.md), BRD PR #2, UX PR #3, architecture PR #4, AGENTS.md (Terraform mandatory), BR-011

## Context

Approved inputs: BRD head `2279e1a76d9865d63e6d0b399831ed41c72191be`, UX head `23941092783f85e1b4f32ed6db7dcdf6f9842b73`, target gcp with Terraform.

Both environments are on GCP and Terraform is mandatory, with defined state, locking, access, credentials, review, apply, verification and recovery. CI is GitHub Actions. The repository is private on a free plan, so GitHub gates are advisory. The owner chose project IDs `dev-archivist` and `prod-archivist`, region `europe-west1`, a budget alert at 5 EUR per month, and Vertex AI data caching off (now not applicable: no Vertex AI in the answer path, ADR-007).

## Decision

- Two GCP projects, `dev-archivist` and `prod-archivist` (Terraform variable defaults), created and billed by the owner; region `europe-west1`.
- `infra/bootstrap` (applied by the owner once per project) creates the state bucket (versioned, private), the GitHub OIDC Workload Identity provider bound to this repository, two service accounts (`deployer`, bound to the env branch ref `development` or `main`; `planner`, read-only, any ref of this repo), and `google_billing_budget` for the project (`budget_amount` 5, `budget_currency` EUR, which must equal the billing account currency; alerts at 50, 90, 100 percent actual and 100 percent forecast). Vertex AI data caching is not applicable while `model_backend = gemini_api`; it is turned off if the backend is ever switched to Vertex AI.
- `infra/app` (applied by CI after a human-approved merge) holds all workload resources, same code for both envs, differing only in tfvars and backend config.
- GCS backend with native locking; object versioning for state recovery. No service account keys; no secret values in state.
- Plan on every infra PR (planner, `-lock=false`), posted for review; apply from the saved plan after merge with a guard that fails on destroying Firestore, the corpus bucket or the state bucket.

## Alternatives and consequences

- One project with name prefixes: weaker isolation of IAM, data and spend. Rejected.
- Service account JSON keys in GitHub secrets: long-lived credential. Rejected.
- Budget in `infra/app`: the CI deployer would need billing-account rights. Rejected.
- Consequences: the deployer SA needs broad rights in its own project to run Terraform; the WIF ref condition and the human merge gate are the controls. A budget alerts but does not stop spend. Project IDs are global and may be taken. Bootstrap is a manual owner step and its drift is checked by re-running its plan.

## Verification and approval

Verified as listed in the SAD test strategy. Applicable decision: the human architecture decision on the architecture PR head.
