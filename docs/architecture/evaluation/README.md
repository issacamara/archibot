# Evaluation v2 · Software architecture document

[Approved snapshot](https://github.com/issacamara/archibot/tree/0ed8170e9c0e6e64b608e8a72f5e4eebcb878726/docs/architecture/evaluation) · [Owner approval](https://github.com/issacamara/archibot/pull/87#issuecomment-7895999217) · [Epic #88](https://github.com/issacamara/archibot/issues/88)

The [28 decisions](architecture-interview.md) govern the [design](design-v2.md), [scoring](scoring-v2.md) and [bank](questions-v2.json). The [business](sources/evaluation-business/brd-evaluation.md) and [UX](sources/evaluation-ux/ux-evaluation.md) sources and prototype preserve v1 for traceability only. The changes below supersede their manual saves, manual-only grading, browser execution and 50-item assumptions. BR-010 remains a separate owner trial.

## Acceptance and interaction contract

| Requirement | What the owner can verify |
|---|---|
| BR-017 / AC-021 / UX-021 | Select one, any subset, categories or all 70 and see the count. Settings persists defaults, favorites, preferred free fallbacks and selection across devices. Search by provider or model, filter free or paid, see price, context and last refresh. Ask and New run expose answer choice. New run adds a distinct judge. Start snapshots both. Only prompt and mode enter the ordinary Ask pipeline. |
| BR-018 / AC-022 / UX-022 | Review prompt, response type, citations, references, rubric, machine explanations and adjustments. Pass or fail immediately saves an override. Clear it to restore machine precedence. Debounce notes, flush on navigation and show saving, saved, retry or conflict. Keep local edits on conflict and offer reload or reapply after comparison. |
| BR-019 / AC-023 / UX-023 | Start saves immediately. Close the browser, reopen history and see current progress. Pause requires manual resume. Waiting shows reset timing and resumes automatically. Cancel keeps completed and in-flight results, with unprocessed items visible. |
| BR-020 / AC-024 / UX-024 | Reject unauthorized access. Confirm deletion or dismiss without effect. Stop active work before deletion. Hide deleted runs immediately, purge children and release index references safely. No expiry. |
| BR-021 / AC-025 / UX-025 | Open one report. Show counts, coverage, pass rate, mean, explicit agreement, category and actual model pairs, switches, usage and available costs. Separate response kind from verdict and execution errors. No cross-run comparison. |
| BR-022 / AC-026 / UX-026 | Retry failed stages only. Preserve the original answer for a pending judge. Offer manual review if evidence is unavailable. |
| UX-027 | Use every control by keyboard at mobile width, retain focus after dialogs, announce status changes without moving focus and distinguish states with text. |

## Boundaries and data

[ADR-012 (evaluation)](ADR-012-evaluation-runs.md) · [API and task contract](contracts.md) · [Component source](component-evaluation.puml) · [Interactive diagram](component-evaluation.archify.html) · [Archify receipt](component-evaluation.archify.finalize-summary.json) · [Data model](class-evaluation.puml) · [Execution](sequence-evaluation.puml) · [Deployment](deployment-evaluation.puml) · [Worker notes](worker.md)

Keep React/Vite and FastAPI. IAP protects every owner endpoint. Reuse existing identity, origin and body guards. Scope Firestore lookups to the verified owner, never an owner ID supplied by the browser. No direct client database access. Limit task payloads to opaque IDs and revisions. Only the queue invoker can call the private worker. Give its runtime only required datastore, queue enqueue, versioned index read and provider secret access. Redact credentials, prompts, answers, notes and passages from telemetry. Treat all model text as untrusted data, render safely and isolate judge instructions from answer and evidence. Reject unknown citation IDs, malformed scores and unrecognized task stages.

Pin immutable GCS versions before processing. Use a transactional reference registry shared with cleanup. Cleanup claims only unreferenced versions and prevents a new pin during deletion. Tombstone a deleted run before purging items, attempts and references idempotently. Deny stale writes after tombstoning. Retain original answer and judge attempts when an override changes. Keep retrieved IDs and scores instead of copying book passages. Unavailable evidence requires manual review.

## Verification and release

Use the Firestore emulator, fake clock and provider doubles. Exercise each acceptance row above. Race starts, retries, deletion and conflicting edits. Inject stale tasks, index rotation, interrupt both stages, test UTC rollover with simultaneous Ask calls, paid opt-in and alias collisions. Verify all seven groups, scores either side of 80, excluded dimensions, critical failures, Q55–56 and zero denominators. Run Chromium accessibility tests and simulate a full 140-call run. The owner runs the live bank after implementation.

Require CI lint, typecheck and OpenAPI drift, test, build, security, terraform, workflow-lint and tracked-build-output. Follow repository workflows including uv run pytest, uv run ruff check ., npm --prefix web test -- --run, npm --prefix web run build, Docker smoke, pip-audit, npm audit and Trivy. Record per-criterion evidence for issue and epic PRs.

Terraform extends infra/app in separate development and production projects. Use each environment's restricted versioned GCS state and backend locking. Use federated deployment identities and Secret Manager. Review plans for queue concurrency one, worker scale to zero, service identities, OIDC audience, invoker policy, indexes and preservation of pinned objects. Apply reviewed environment plans in serialized deployments. Recover damaged state from a verified generation after stopping writes and reconciling a fresh plan.

Deploy compatible additive data changes and worker before enabling API dispatch. Use the same immutable image digest with separate entry points. Verify development after development merge, then separately approve main promotion. Check /health, IAP, rejected anonymous worker calls, authenticated fixture completion and quota wake-up. Monitor queue age, expired leases, pending judgments and error counts without content. If verification fails, disable dispatch, pause the queue, restore compatible revisions and configuration, preserve records and pins, review a corrective Terraform plan and replay only unfinished safe stages after smoke tests.

## Implementation note: scoring

`archivist/scoring.py` implements [scoring-v2](scoring-v2.md) as pure functions (`score_item`, `final_verdict`, `build_report`) over validated judge output. Thresholds use unrounded scores; rounding is display-only. No component, deployment or contract change, so the .puml sources and Archify visuals are unaffected.

## Implementation note: run persistence and index protection

`archivist/runs.py` persists runs and items in Firestore (`evaluation_runs`, `evaluation_items`, `evaluation_slots`, `evaluation_idempotency`) through the `archivist/docstore.py` transaction seam. Starting a run snapshots settings, selected questions and the current index version, claims the owner's single active slot, records the idempotency key and pins the index in one transaction. All reads are scoped to the verified owner. Evidence is stored per attempt with a revision fence. Deleting a terminal run tombstones it, releases the index pin and then purges items, so stale writers are refused. `archivist/index_pins.py` is the transactional reference registry: `ingest.prune` claims only unreferenced versions (a claimed version cannot be pinned) and deletes nothing if the registry is unreachable. HTTP routes, worker leasing and quota counters follow in #92, #96 and #97. The ingest job needs Firestore access (`roles/datastore.user`) for pruning to proceed; until #101 grants it, pruning is skipped and indexes are retained. The data model and component sources are unchanged, so the .puml sources and Archify visuals are unaffected; the API contract is unchanged until #97, so OpenAPI and generated types are too.

## Implementation note: owner API

`archivist/evaluation_routes.py` serves `/api/evaluations` (start, history, detail with the single-run report, item detail, optimistic review, pause, resume, cancel, retry and delete) over `RunService` and `Engine`, with the schemas added to `docs/architecture/contracts/openapi.yaml` and `web/src/api/schema.d.ts` regenerated. Decisions on status codes, idempotency, review and deletion are in [contracts.md](contracts.md#implemented-owner-api-97). No component, class, sequence or deployment source changes, so the .puml sources and Archify visuals are unaffected; the worker, queue and IAM remain #101.

## Implementation note: setup, progress and history UI

`web/src/screens/evaluation/` (`EvaluationSetup`, `EvaluationProgress`, `EvaluationHistory`) calls the #97 API through `web/src/api/client.ts`: start with an `Idempotency-Key` kept for an unchanged retry, cursor history, run detail polled every 3 seconds until terminal, actions with their own key, and delete. The shell gains an Evaluations destination and the API serves `/evaluations`, `/evaluations/new` and `/evaluations/{run_id}` as client routes. Review, the report and item detail stay for #100. The API contract, OpenAPI file and generated types are unchanged. UX behavior is in [Screen E](../../ux/ux-archivist.md); the new run-screen state source is `docs/ux/state-archivist-evaluation-run.puml`. The component, class, sequence and deployment sources are unaffected. Archify is not installed in this environment, so no companion visual was generated for the new state diagram (recorded as a gap on the PR). Chromium journeys are in `tests/e2e/test_evaluations.py`; the fake queue never runs a worker, so runs stay queued and no provider is called.
