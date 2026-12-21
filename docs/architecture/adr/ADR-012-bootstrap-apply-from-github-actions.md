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

1. Add a workflow `bootstrap-apply.yml` (implementation, later issue) that runs `infra/bootstrap` for the **dev** environment, which has state, in two stages. It is `workflow_dispatch` only, runs only on `refs/heads/development` and only for `github.triggering_actor == issacamara`. Input: `stage` (`identity-add`: `retain_legacy_github_bindings=true`; `identity-prune`: `false`). No other trigger, no pull request trigger, no fork access. Working default D1: prod is out of scope for now (no prod input or environment); a later amendment adds it.
2. Three jobs. `preflight` has no environment and no secret and prints the commit and hashes of the workflow, `infra/bootstrap` and the guard, plus plan-time static checks; the owner compares them with the approved implementation merge commit before approval 1. `plan` (environment `bootstrap-dev`) saves a plan, applies a deny-by-default stage guard and publishes a redacted summary. `apply` applies exactly that saved plan after approval 2. `bootstrap-dev` requires reviewer `issacamara`, allows only the `development` branch and has self-review prevention off (D2, accepted risk mitigated by the hash job, the ruleset and CODEOWNERS). There is no auto-apply.
3. Credential: a dedicated `bootstrap-runner` service account created by the owner outside Terraform, disabled between stages, with minimal project roles granted under an IAM condition `request.time < timestamp(creation + 24h)` plus `billing.costsManager` on the billing account (D3). The owner creates a JSON key per stage and stores it as the environment secret `BOOTSTRAP_SA_KEY`. Key, secrets, billing role, service account, environment and then the workflow are deleted after the cutover (D4). Scope, deletion and leak response are in the design (section 3).
4. State: bootstrap state moves to `<project>-tfstate`, prefix `bootstrap`, with GCS native locking. The owner uploads the local state once as an object. The workflow refuses to run without it. Plans are stored in the same bucket under `bootstrap-plans/` (never a GitHub artifact) with a prefix rule that also expires noncurrent versions after one day, and apply verifies the SHA-256 from the plan job output. Narrowing the planner and deployer to the `app/` prefix is part of the cutover work, merged before the first dispatch.
5. The stage guard is deny by default per stage: allowed resource types, addresses, actions and changed attributes, the exact provider condition and mappings, the exact planner permission list, role and member allowlists, no change to the runner's own bindings.
6. Preconditions the owner completes before creating the key: a ruleset on `development` (pull request required, no force push or deletion, required checks, no bypass), CODEOWNERS and the implementation merged, the environment and the runner service account configured, the state uploaded.
7. Verification after each stage: Verify deployer identity, green Deploy dev authentication, `plan-dev`, a real dev plan and apply proving `queueAdmin` is sufficient. Failure handling, rollback (a forward fix; slug-based access cannot be restored after the rename) are in the design (sections 6 and 7).

## Alternatives and consequences

- Owner applies locally (ADR-005 as written): rejected by the owner; it stays as the documented fallback.
- Manage the runner service account and environment in Terraform: rejected, a plan must not revoke or alter the credential applying it. Acknowledged deviation from Terraform-only; the owner confirms at the gate.
- Use the existing deployer or planner via Workload Identity: rejected, they are the broken identities and lack the rights.
- Workload Identity for the bootstrap runner from GitHub: rejected, circular (it is the thing being repaired).
- Owner's personal credential or an impersonated 1 hour access token as the secret: the personal credential is rejected (broader than needed, outlives the task). The impersonated token is stronger on lifetime but expires before an approval wait, so it cannot span the two approvals reliably; allowed only as a fallback if the owner prefers to re-mint it per job.
- GitHub artifacts for the plan: rejected, public repositories expose artifacts to anyone.
- Consequences: for the window of the cutover a key that can change project IAM exists in GitHub; this is an accepted, time boxed risk controlled by the environment gate, ruleset, pre-approval hashes, guard, IAM condition expiry, a disabled service account between stages and owner deletion. The sole reviewer can approve their own dispatch (D2). The workflow can change IAM, which makes workflow edits on `development` security relevant. Moving state into GCS needs a one-time owner upload and a `backend "gcs"` block, which changes the local-use steps in the README. State bucket becomes self-hosting (bootstrap manages the bucket holding its own state), so a destroy guard and `prevent_destroy` are required. ADR-005 text stays as history; this ADR supersedes only its bootstrap apply path.

## Verification and approval

Verification of the design is by the criteria in design sections 6 and 9, executed when the implementation issues run. Acceptance: AC-1 (ADR, design, `.puml`, Terraform and GitHub resources) by this PR; AC-2 by the owner decision on the exact head. Archify is not installed in this environment: the `.puml` has no `.archify.json`, `.archify.html` or receipt; that is a recorded known gap that does not block approval (operating guide).
