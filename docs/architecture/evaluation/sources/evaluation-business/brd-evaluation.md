# Archibot evaluation business requirements

## Identity and sources

- Artifact — BRD-evaluation v1, proposed for owner review
- Phase — Business
- Approved intake — [PR #87](https://github.com/issacamara/archibot/pull/87), merged at `d96b12aa7ce20c650430029ba533792d6a74ce15`
- Existing requirements — [Archibot BRD](https://github.com/issacamara/archibot/blob/d96b12aa7ce20c650430029ba533792d6a74ce15/docs/requirements/brd-archivist.md)
- Question source — Reviewed DMBOK2 practice bank, Q01–Q50
- Skill — Factory Business Domain Elicitation, revision `a0b00b49b3438a60741c8563c424a0982c2e6a67`, generic bank

## Problem and outcome

The owner needs repeatable evidence of how accurately Archibot answers from DAMA-DMBOK2. The owner selects a set of questions, reviews the app's answers against the source, and keeps selected evaluation runs for comparison after changes. The owner will run the live evaluation after the feature is implemented. Delivery verification uses controlled fixtures independently of that owner run.

## Scope and business rules

- The authenticated owner is the sole operator and reviewer. The initial bank contains the 50 reviewed questions.
- Evaluation calls use the normal answer behavior, including retrieval, citations, model fallback and usage limits. The rubric and suggested reference pages are available for review and excluded from the answer request.
- A pass requires the answer to satisfy the rubric and the cited passage or passages to support the material claims. Equivalent wording and other valid citations earn credit. Reviewers may mark fail or skip and attach notes.
- Extend BR-006 to allow persistence of evaluation runs the owner explicitly saves. A saved run includes its selection, question-bank version, per-item responses and citations, review decisions and notes, execution states and available run provenance.
- Continue to apply the BR-010 acceptance trial under its existing criteria. The evaluation feature has no automatic pass threshold. Automated grading, custom bank editing and automated run comparisons are outside the first version.

## Requirements and acceptance criteria

| ID | Priority | Requirement | Observable acceptance criterion |
| --- | --- | --- | --- |
| BR-017 | Must | Select and run items from the versioned bank | AC-021. The owner can start one item, a subset or all 50. The app shows the selection count. Each selected item reaches the same answer behavior and mode as a regular Ask request. Inspect a captured request to confirm it contains neither a rubric nor suggested reference pages. |
| BR-018 | Must | Review model answers and citations | AC-022. Each answer can be reviewed alongside the prompt, response, citations, rubric and reference pages. The owner can mark pass, fail or skip and enter a note. The saved answer and citations remain stable when grading changes. |
| BR-019 | Must | Save and resume deliberately | AC-023. Generate answers and leave without saving. Reopening evaluation shows no saved run for those answers. Explicitly save a partial run, reopen it in another session, and verify its exact responses, citations and grades. Continue processing or reviewing pending items without repeating completed requests. |
| BR-020 | Must | Manage saved run access and retention | AC-024. An unauthorized caller cannot read, modify or delete a saved run. The owner can delete a run and it no longer appears or opens. Score edits persist only after explicit save. |
| BR-021 | Must | Summarize evaluation outcomes and context | AC-025. Show counts by category and overall. Each item belongs to one state in the summary. Show pass, fail, skipped, awaiting review, awaiting answer, clarification and service error distinctly. Show the bank version and available corpus and model metadata, with missing values clearly indicated. |
| BR-022 | Must | Recover from an interrupted or failed request | AC-026. After a controlled quota or transport failure, the owner can inspect completed responses and the failed item. Explicit retry applies only to the selected failed item and leaves other responses and grades intact. |

## Measurement

- **Review completion** — Verdicts divided by selected items, with skipped, unresolved and failed requests visible. Source is the run summary. Observe per run. Baseline begins with the first owner run.
- **Verified pass rate** — Pass divided by pass plus fail. Display the denominator and the count of ungraded items. Compare across runs using the same bank version and with the model and corpus context visible. No threshold is set for the practice bank.
- **Resume fidelity** — All saved responses, citations and verdicts match after reopening. Verify with a controlled interrupted run before release.

## Business models

- [Owner use cases](use-case-evaluation.puml)
- [Run and review activity](activity-evaluation.puml)

## Interview and decision log

| Status | Decision | Source | Applies to |
| --- | --- | --- | --- |
| Proposed | Allow an explicit save before every item has finished. Reopen and continue remaining items on demand. Require another explicit save for later edits. | Recommended default for prior intake questions | BR-019, BR-020 |
| Proposed | Classify clarifications separately. Allow an explicit retry for service errors, with unresolved items excluded from the verdict rate. | Recommended first-release scoring behavior | BR-021, BR-022 |
| Proposed | Keep saved runs until the owner deletes them. | Follows the existing saved-entry retention model | BR-020 |
| Confirmed | The owner explicitly saves selected runs, resumes review and can delete them. | Approved Intake v1 | BR-019, BR-020 |
| Confirmed | The owner runs the live evaluation after full implementation. | Owner in Codex following the intake merge | BR-017 through BR-022 |
| Deferred to Architecture | Storage boundaries, version identifiers, usage controls and handling simultaneous edits or requests. | Intake handoff | BR-019 through BR-022 |

## Approval

Pending Business decision on v1 and the proposed rules above. The Business gate precedes UX/UI. Archify companion visuals were unavailable in the current shell. The PlantUML sources are included for review.
