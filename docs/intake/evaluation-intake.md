# Archibot evaluation intake

- Artifact ID — INTAKE-evaluation
- Version — v1
- Project — [Archibot](https://github.com/issacamara/archibot)
- Development reference — `e8bbb488871404cc24e3f6e3f7b339622ed2c480`
- Factory revision — `a0b00b49b3438a60741c8563c424a0982c2e6a67`, GCP target. [Factory setup approval](https://github.com/issacamara/archibot/pull/1#issuecomment-7307956119)
- Inputs — Owner's request in Codex and the reviewed 50-question DMBOK2 bank, Q01–Q50, with rubrics and printed page references.

## Request and outcome

The Archibot owner wants to evaluate how well the app answers from DAMA-DMBOK2 and to use saved results as a baseline after model or retrieval changes. The owner chose explicit saving, the ability to resume a saved run, and deletion of saved runs.

## Classification and scope

New feature idea for the existing single-owner app. Use a versioned 50-question bank. Allow a selected subset or the full bank. Send each question through the app's normal answer and citation flow. Keep grading references out of the answer request. Present answers, citations and scoring criteria for manual review. Capture pass, fail and skip with notes, and account for unanswered items, clarification requests and service errors in run results.

Store a run after the owner explicitly saves it. Keep the exact answers and citations with the scores, notes and question-bank version. Reopen a saved run for further review using the original responses. Provide deletion and a summary by category. Capture useful provenance for comparisons, including corpus and model configuration when available.

Business should define the addition to BR-006 for deliberately saved evaluation data. The existing BR-010 acceptance trial continues under its own criteria. Automated grading and generalized dataset management are outside this first release.

## Skill matches and gaps

Candidates come from the Archibot factory catalog at the factory revision above.

- **Business domain elicitation** for retention, reviewer workflow and success criteria. Read the approved intake and existing BRD before drafting requirements and acceptance criteria.
- **Threat modeling** at Architecture for owner access, saved-run data and protection of the grading references. Use the approved requirements, data flows and trust boundaries.
- **Test strategy design** at Architecture for traceable coverage of explicit saving, resumption, deletion, scoring and answer failures. Use the approved requirements and API contracts.

No skill gap blocks intake. Business should settle how partially completed runs are saved, whether later score edits require another explicit save, and how skipped items and clarification requests appear in the summary. Architecture should confirm version identifiers and how a full run fits the existing API quota and provider limits.

## Recommendation

After owner approval, record the intake decision and submit an intake-only PR targeting development. Hand the merged intake to Business for requirements and acceptance criteria. UX/UI and Architecture follow their respective approvals before Orchestration prepares implementation issues.

## Human decision

The owner has approved the direction of explicit saving and resumable review in Codex. The formal Intake decision applies to this version of the record.
