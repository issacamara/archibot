# ADR-014 Rename the public Cloud Run service to archibot

Proposed for issue #176 (BR-023). Amends [ADR-011](ADR-011-archibot-identity.md), which kept deployed resource identifiers.

## Decision

Create a new Cloud Run service `archibot` next to `archivist` in one Terraform apply. Rename nothing else.

- `infra/app`: `service_name = "archibot"`. Give the service, its invoker binding, both IAP accessor bindings and the IAP settings new resource addresses (`web`). Forget the old five with `removed` blocks (`destroy = false`), so the apply destroys nothing and the old service keeps serving. Raise `required_version` to `>= 1.7`.
- Workflows and runbook: `SERVICE` becomes `archibot`. Image repository, job, worker, queue, service accounts, database, secrets and state are unchanged.
- The existing first-deploy path covers the new service: it starts on the placeholder image, then the candidate is smoked through IAP before traffic moves. The IAP OAuth client is reused.
- UI (BR-024): filter dropdown options to `free` or the current value. No API or data change.

## Alternatives

Changing the name on the existing resource forces a replacement, which deletion protection blocks and which would leave downtime and no fallback. A custom domain costs more and leaves the service name unchanged.

## Verification

- Terraform tests: service name is `archibot`. PR plan shows additions and forgotten addresses, no destroy of data resources.
- After dev deploy: new URL answers for the owner, refuses anonymous requests, saved entries are listed, the invoker is the IAP service agent only, drift check is clean, an evaluation run starts.
- UI unit tests for each dropdown: paid hidden, current paid or retired value kept.

## Cutover and recovery

The owner deletes the old service by hand after verification:

```sh
gcloud run services delete archivist --region europe-west1 --project <project>
```

Until then, recovery is reverting the change and re-adopting the old five resources with `import` blocks. Production has no deployment yet, so its first apply creates `archibot` only.

## Risks

- Both services run during the cutover, each with its own in-memory daily ask counter.
- Bookmarks to the old URL break.
- The dev deploy applies this on merge; no local plan was possible, so the PR Terraform plan is the check.
- Visual: Archify is not installed here (known gap).
