# ADR-012: Apply infra/bootstrap from an approval-gated GitHub Actions workflow

## Identity and status

- ID: ADR-012-bootstrap-apply-from-github-actions
- Owner: sf-architect-agent (author); decision: repository owner `issacamara` at the architecture gate (exact PR head)
- Status: Proposed (becomes Accepted when the owner approves the exact head of the architecture PR)
- Amends: [ADR-005](ADR-005-terraform-projects-state-and-identity.md) (bootstrap is "applied by the owner" with local state and owner credentials). Related: [ADR-011](ADR-011-archibot-identity.md), issue #126, PR #72, epic #88
- Owner decision relayed in chat (option 1): a one-time, manually dispatched, approval-gated workflow that plans and applies `infra/bootstrap` with a short-lived credential the owner creates, stores as a protected environment secret and deletes after the cutover
- Design: [bootstrap-apply-design.md](../bootstrap-apply-design.md). Visual source: [sequence-bootstrap-apply.puml](../sequence-bootstrap-apply.puml)

## Context

Deploy dev and `plan-dev` fail at `google-github-actions/auth` with "The given credential is rejected by the attribute condition". The deployed provider most likely still holds the slug-based condition `issacamara/archivist`, while the repository is now `issacamara/archibot`. ADR-011 and the README require a two-stage bootstrap cutover. The owner does not want to run Terraform locally. ADR-005 says agents never apply bootstrap and the owner does so with their own credentials. Bootstrap cannot use the deployer or planner identity: those are the identities that are broken, the deployer lacks billing and Workload Identity administration rights, and the change must not be applied by the thing it modifies. The bootstrap state is a local file on the owner's machine (README). The repository is now public, so run logs and artifacts are world readable.

## Decision

1. Add a workflow `bootstrap-apply.yml` (implementation, later issue) that runs `infra/bootstrap` for one existing environment. It is `workflow_dispatch` only, runs only on `refs/heads/development`, and has inputs `environment` (dev or prod) and `stage` (`identity-add`: `retain_legacy_github_bindings=true`; `identity-prune`: `false`). No other trigger, no pull request trigger, no schedule, no fork access.
2. Two jobs. `plan` saves a plan, applies a stage-specific guard and publishes a redacted review summary. `apply` applies exactly that saved plan, after a second approval. Both jobs use the protected GitHub environment `bootstrap-<env>` (required reviewer `issacamara`, deployment branch limited to `development`, self-review allowed because the owner is the only reviewer). There is no auto-apply.
3. Credential: a dedicated service account `bootstrap-runner` in each project, created by the owner outside Terraform, with a JSON key the owner creates just before dispatch and stores as the environment secret `BOOTSTRAP_SA_KEY`. Smallest roles, creation, lifetime, deletion and leak response are in the design (section 3). The key, then the service account and the billing role, are deleted after the cutover.
4. State: bootstrap state moves to the existing private versioned bucket `<project>-tfstate`, prefix `bootstrap`, with GCS native locking. The owner uploads the existing local state file once with a plain object copy (not a Terraform command). The workflow refuses to run when that object is absent (no empty-state apply). Plans are stored privately in the same bucket under `bootstrap-plans/`, never as GitHub artifacts, and the apply job verifies their SHA-256 against the value printed by the plan job.
5. A stage guard rejects any plan that deletes or replaces anything outside the stage's expected set, anything touching the state bucket, pool, service accounts or budget, and any IAM grant of a role outside the committed role allowlist.
6. Scope: environments that already have bootstrap state (dev now). First-ever bootstrap of a project without state (prod today) is not covered; see the open question in the design.
7. Verification after each stage: dispatch Verify deployer identity, then a green Deploy dev authentication step, then a real dev plan and apply proving the deployer's `roles/cloudtasks.queueAdmin` is sufficient. Failure handling and rollback are in the design (sections 6 and 7).

## Alternatives and consequences

- Owner applies locally (ADR-005 as written): rejected by the owner; it stays as the documented fallback.
- Use the existing deployer or planner via Workload Identity: rejected, they are the broken identities and lack the rights.
- Workload Identity for the bootstrap runner from GitHub: rejected, circular (it is the thing being repaired).
- Owner's personal credential or an impersonated 1 hour access token as the secret: the personal credential is rejected (broader than needed, outlives the task). The impersonated token is stronger on lifetime but expires before an approval wait, so it cannot span the two approvals reliably; allowed only as a fallback if the owner prefers to re-mint it per job.
- GitHub artifacts for the plan: rejected, public repositories expose artifacts to anyone.
- Consequences: for the window of the cutover a key that can change project IAM exists in GitHub; this is an accepted, time boxed risk controlled by the environment gate, branch rule, guard, short lifetime and owner deletion. The workflow can change IAM, which makes workflow edits on `development` security relevant. Moving state into GCS needs a one-time owner upload and a `backend "gcs"` block, which changes the local-use steps in the README. State bucket becomes self-hosting (bootstrap manages the bucket holding its own state), so a destroy guard and `prevent_destroy` are required. ADR-005 text stays as history; this ADR supersedes only its bootstrap apply path.

## Verification and approval

Verification of the design is by the criteria in design sections 6 and 9, executed when the implementation issues run. Acceptance: AC-1 (ADR, design, `.puml`, Terraform and GitHub resources) by this PR; AC-2 by the owner decision on the exact head. Archify is not installed in this environment: the `.puml` has no `.archify.json`, `.archify.html` or receipt; that is a recorded known gap that does not block approval (operating guide).
