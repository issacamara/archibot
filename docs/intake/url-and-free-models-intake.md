# Intake: Cloud Run URL and free-only model dropdowns

- Artifact ID: INTAKE-url-free-models
- Version: v1
- Owner: issacamara
- Development reference: `951c4a1408268845e5a7efadbff91742dfdbe2ef`
- Factory revision: `a0b00b49b3438a60741c8563c424a0982c2e6a67`, GCP target
- Related: issue #174; ADR-011 (identity cutover, issue #77)

## Request and outcome

1. The URL Cloud Run shows must say `archibot`, not `archivist`.
2. Model dropdowns must list free models only. The full OpenRouter list is too long to show on the page.

## Classification and scope

Both are improvements.

**URL.** The URL comes from the Cloud Run service name (`local.service_name` in `infra/app/main.tf`). ADR-011 deliberately kept deployed resource identifiers, so this amends it. A service cannot be renamed in place: a new `archibot` service replaces the old one, with a new URL. It touches Terraform, IAP access and settings, deploy workflows, scripts and tests. The service has deletion protection.

Proposed scope: rename the user-facing service only. Keep the job, private worker, task queue, Artifact Registry repository, service accounts, Firestore database, IAM role and project IDs. Create the new service, verify it, then remove the old one.

**Dropdowns.** Four selects: Settings default answer and judge, Ask answer model, Evaluation setup. Proposed scope: list free models only, even when paid models are allowed. A saved paid or retired choice stays visible as the current value. The Settings model card list and its filters are unchanged. UI only; no API change.

## Skill matches and gaps

- factory-test-strategy-design (Architecture): coverage for the service cutover and dropdown filtering.
- factory-threat-modeling (Architecture): check that the new service keeps IAP-only access.
- No blocking gap. Archify is not installed, so phase visuals are a known gap.

## Recommendation

Next phase is Business: small BRD addendum for both, then UX, Architecture, Orchestration. The URL change cannot use the fast lane (infrastructure). The dropdown change qualifies if delivered alone.

## Open questions

- Is the service-only rename enough, or must every `archivist-*` resource be renamed? The wider rename replaces accounts, repository and worker too.
- Is production deployed? Not verified. Architecture confirms this.
- Should the Settings model card list also show free models only?
