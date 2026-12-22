# GCP deployment

Both development and production use gcp. The approved architecture (SAD, ADR-001 to ADR-007) is implemented; the live run on a real project is the owner's step (#24).

- Infrastructure: Terraform in `infra/bootstrap` (once per project, applied by the owner) and `infra/app` (applied by CI); state, access, credentials and recovery are in ADR-005 and `README.md`.
- Deployment: `.github/workflows/deploy-dev.yml` on pushes to `development` and `.github/workflows/deploy-prod.yml` on pushes to `main`; candidate and artifact identity, smoke checks, failure handling and rollback are in ADR-006 and the root `README.md`.
- Operation: `docs/operations/runbook-archibot.md` (first deploy, ingest, rollback, promotion, recovery, hotfix).

Human decisions are recorded in the linked GitHub issues and pull requests.
