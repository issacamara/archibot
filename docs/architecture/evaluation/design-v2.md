# Archibot evaluation design v2

Approved architecture · [Decision log](architecture-interview.md) · [Scoring rules](scoring-v2.md) · [Question bank](questions-v2.json)

## What changes in the approved requirements and UX

The owner starts a run using a selection of the 70 bank items. The five original categories, reliability and adversarial each contain ten questions. The owner can select any subset and review one run at a time. Live evaluation remains the owner's activity after implementation. The existing acceptance trial retains its own criteria.

Starting a run saves it immediately. Keep results until the owner deletes them. Show progress and execution status in the saved-run list. Closing the browser leaves the worker running. In the review view, automatically save verdicts immediately and notes after a short pause. Display save progress and recovery actions. Keep local edits on a conflict. The original automated assessment remains visible when a reviewer overrides it. The original manual Save run prototype and the explicit-save criteria in BR-019 and BR-020 require revision.

Provide model selection in Ask and in evaluation setup. Settings includes preferred answer and judge models, favorites, free fallbacks, paid opt-in, default selection and catalog refresh. Use the approved defaults from decision 20. Show compatible models, pricing, context and last refresh. Refresh daily or on demand. Pricing is informational. The owner must select paid models deliberately.

## Execution and evidence

The owner accesses the existing Cloud Run API through IAP. The API saves the selected question snapshots and initial configuration in Firestore. Cloud Tasks dispatches work to a dedicated authenticated Cloud Run worker under a restricted service account. The worker shares the existing answer code, loads the appropriate index and scales to zero when idle. Provision queue, worker and permissions through Terraform. The browser-coordinated execution in Architecture v1 is superseded.

For each item, generate with the normal answer pipeline. Keep the rubric out of the answer request. Persist the response, citations, ordered retrieved IDs, retrieval scores and index version. Retain each referenced index through cleanup. For judging, reconstruct the evidence, include the reviewed rubric and treat the question, model response and passages as data. Use a judge distinct from the model that generated the answer, including after fallback. Capture the actual answer and judge model identifiers, available versions, and usage for each item.

Apply the approved weighting and thresholds in the application from the judge's structured scores. Across all 70 cases, show justified exclusions and proportionally adjusted weights. Missing required evidence fails the item. Display the explanation and critical flags for review. Grade clarification requests against the missing context and the item rubric. Retain the response type separately from the score, count each item once and send ambiguous cases to manual review. Track pending assessments and allow retry of the judge alone. Provide manual grading when automated evidence is insufficient. Show final verdicts, coverage, category summaries and actual model breakdowns within the run.

## Controls and failure handling

One active run and one question in flight. Show queued, running, paused, waiting for quota reset, completed, completed with errors or cancelled. Pause requires explicit resume. Cancel stops new calls, retains outputs from the in-flight request and permanently ends execution. Preserve unprocessed items and completion history. Retry failed stages without repeating successful ones.

Firestore tracks the shared UTC daily allowance of 200 generation and judging calls. Evaluation uses at most 150, reserving 50 for interactive use. At one generation and one assessment per item, a full run uses 140 calls before retries and fallbacks. Free fallback applies to model availability failures. When shared free quota runs out, save progress and resume automatically at the affected stage when quota returns. Respect provider timing and user controls. A judge failure after usable fallbacks are exhausted leaves the item pending and allows later items to run.

## Verification before delivery

Use fixtures for all seven categories. Verify eligibility and fallback, no self-grading, evidence reconstruction after index rotation, no lost owner edits, no duplicate completed work, quota boundaries and resumption. Test cancellation during generation and judging, automatic saving, missing evidence, manual overrides and score thresholds. Verify worker-only invocation, owner-only data access and deletion of related data. Exercise the new flows from keyboard and mobile layouts.

See the [approved scope and delivery contract](README.md).

## Implementation note: integrated verification

`tests/integration/` (harness plus `test_evaluation_workflow.py`) and `tests/e2e/test_integrated_workflow.py` verify the finished workflow end to end with fixtures (issue #102): the real owner API and the private worker app over one document store, usage store, queue and clock, with a scripted model transport and the Firestore emulator when it is reachable. They add no production code and change no contract, so the .puml sources and Archify visuals are unaffected. [Runbook 10.9](../../operations/runbook-archivist.md) lists what the suite proves, the commands, and the checklist for the properties only a deployed development environment can show (Cloud Tasks reaching the private worker, scale behavior, the heartbeat alert, IAM denials, real quota wake-up and index retention across a re-ingest). The owner runs the live 70-question bank afterward.
