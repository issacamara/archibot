# ADR-006: Digest promotion and verify before traffic

## Identity and status

- ID: ADR-006-digest-promotion-verify-before-traffic
- Owner: sf-architect-agent (author); decision: repository owner at the architecture gate
- Status: Accepted
- Decided by owner in chat, 2026-12-01 (relayed to the architect): none specific; proposed by the architect and accepted with the architecture gate
- Architecture gate: the human decision on the PR head, recorded on the architecture PR, applies to the whole set
- Related: [SAD](../sad-archibot.md), BRD PR #2, UX PR #3, architecture PR #4, operating guide (Development and production)

## Context

Approved inputs: BRD head `2279e1a76d9865d63e6d0b399831ed41c72191be`, UX head `23941092783f85e1b4f32ed6db7dcdf6f9842b73`, target gcp with Terraform.

The operating guide asks for an immutable artifact identity, development verification before a production PR, and defined failure handling and rollback before deployment. Availability is best effort (BR-016) but a broken deploy should not reach the owner. The service is behind IAP (ADR-004) and the image contains both the API and the built React UI (ADR-001).

## Decision

- Build the image once per development merge; deploy by digest. The production workflow copies the exact digest from the dev registry to the prod registry (prod deployer has reader on the dev repo) and never rebuilds. The promotion PR records the digest and must be a merge commit so `HEAD^2` is the reviewed development commit.
- Terraform owns service shape and ignores image and traffic. The workflow deploys `--no-traffic --tag cand-<sha>`, smoke-tests the tag URL through IAP as the deployer SA (`/`, `/health`, entries list, one generic ask), then moves 100 percent traffic.
- Rollback: smoke failure moves no traffic. A later fault is rolled back with `update-traffic --to-revisions=<previous>=100`, then fixed through the normal or hotfix process. Index rollback moves the `index/current` pointer back.

## Alternatives and consequences

- Rebuild per environment: production would run an untested artifact. Rejected.
- Image as a Terraform variable: every deploy is an apply and rollback needs an apply. Rejected for speed of rollback.
- Cloud Deploy: adds a service and pipeline definition for one service and two targets. Rejected.
- Consequences: Terraform plans ignore the running image (deployment evidence records the digest instead); squash or rebase promotions are refused by the workflow; the exact IAP token procedure for the smoke test is confirmed at the first deployment.

## Verification and approval

Verified as listed in the SAD test strategy. Applicable decision: the human architecture decision on the architecture PR head.
