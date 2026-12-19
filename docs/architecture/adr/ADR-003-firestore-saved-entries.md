# ADR-003: Firestore for saved entries

## Identity and status

- ID: ADR-003-firestore-saved-entries
- Owner: sf-architect-agent (author); decision: repository owner at the architecture gate
- Status: Accepted
- Decided by owner in chat, 2026-12-01 (relayed to the architect): PITR off
- Architecture gate: the human decision on the PR head, recorded on the architecture PR, applies to the whole set
- Related: [SAD](../sad-archibot.md), BRD PR #2, UX PR #3, architecture PR #4, BR-006, UX-015 to UX-018

## Context

Approved inputs: BRD head `2279e1a76d9865d63e6d0b399831ed41c72191be`, UX head `23941092783f85e1b4f32ed6db7dcdf6f9842b73`, target gcp with Terraform.

Saved entries hold question, answer and citation only, under 200 after a year, kept until the owner deletes, editable, hard delete, no undo or expiry (BR-006, UX-016 to UX-018). Citation is read-only (UX decision). The owner chose point-in-time recovery off: deleted means gone.

## Decision

Firestore Native mode in `europe-west1`, one `entries` collection, documents `{question, answer, citation: [{chapter, section, page, chunk_ids}], created_at, updated_at, schema_version}`. List ordered by `created_at` descending. Delete is a document delete. No TTL policy. Database delete protection on and the Terraform destroy guard kept; PITR off in both environments; no scheduled export.

## Alternatives and consequences

- Cloud SQL: always-on cost and migrations for one small table. Rejected.
- A JSON object in GCS: cheapest, but read-modify-write without transactions and awkward edits. Rejected.
- PITR on: recoverability for 7 days, but deletion would not be final; declined by the owner.
- Consequences: serverless, inside the free tier at this volume; emulator for integration tests. A deleted or lost entry cannot be recovered; the only recovery path is a manual `gcloud firestore export` the owner chooses to take before a risky change.

## Verification and approval

Verified as listed in the SAD test strategy. Applicable decision: the human architecture decision on the architecture PR head.
