# Archibot evaluation UX specification

Version v1 · Owner review

## Sources and users

Archibot's authenticated owner selects questions, verifies grounded answers, and saves runs for later review. This specification covers BR-017 through BR-022 in approved Business v1. [Intake](https://github.com/issacamara/archibot/pull/87) · [Business decision](https://github.com/issacamara/archibot/pull/87#issuecomment-7888594486)

## Journeys and screens

**Evaluation home.** Add Evaluation beside Ask and Saved answers in the existing navigation. Show New run and saved runs with date, question-bank version, reviewed count and a clear Resume action. The empty state explains how to start a run.

**New run.** List the bank grouped by category. Use checkboxes for individual questions, category selection and all questions. Show the selected count and label the action with it, such as “Run 6 questions.” Keep selection when a category collapses.

**Run and review.** Show run progress, a queue, and the selected item's question, answer and citations. Place the rubric and suggested pages near the verdict controls and identify them as review references. On wide screens, show the queue beside the selected question. On narrow screens, stack the queue and review. Use labeled Pass, Fail and Skip selections and a review note. Keep verdicts editable before saving. Show the saved state next to Save run.

**Summary.** Present overall and per-category counts for pass, fail, skipped, awaiting answer, awaiting review, clarification and service error. Show pass rate with its denominator and show the available bank, corpus and model context. Use text labels for every state.

## States and recovery

| Situation | Presentation and next action |
| --- | --- |
| No questions selected | Show a zero count and disable Run. |
| Run in progress | Update the queue and announce progress without moving focus. Completed responses are available to review. |
| Partial run reopened | Restore the last saved responses and grades. Offer Continue pending questions when there are unanswered items. |
| Clarification requested | Show the request and label the item Needs clarification. Surface this outcome in the summary. |
| Service error | Show the reason when available and offer Retry this question. Keep completed answers and notes visible. |
| Save in progress or failed | Disable duplicate submission during save. Keep edits available after failure and show Retry save. |
| Leaving with unsaved changes | Offer Stay, Discard changes or Save and leave. A failed save keeps the user on the run. |
| Delete saved run | Name the run in a confirmation dialog. On success, return to the list. On failure, keep the run visible with retry. |

## Accessibility

Use existing Archibot typography, colors and focus rings. Label selection groups and inputs, expose the active question in text and control state, and announce progress and save feedback politely. Put focus on the run heading when opening a run and return focus after a canceled confirmation. At 320 CSS pixels and 200% zoom, actions and content should reflow without horizontal scrolling. Use a vertically stacked summary on narrow screens. Verify keyboard-only operation, visible focus, light and dark contrast, and dialog focus management in the implemented app.

## UI acceptance criteria

| ID | Business link | Observable behavior |
| --- | --- | --- |
| UX-021 | BR-017 | Select one item, a category or the entire bank and see the correct count before starting. |
| UX-022 | BR-018 | Navigate between answered items and record different verdicts and notes. Read citations and rubric in the same review. |
| UX-023 | BR-019 | Save a partial run, reopen it and see the same responses and scores. Continue pending items without replacing prior responses. |
| UX-024 | BR-020 | Cancel deletion and retain the run. Confirm deletion and see it removed from the list. |
| UX-025 | BR-021 | Inspect counts and model context. Clarifications and request errors remain distinguishable from grades. |
| UX-026 | BR-022 | Retry a failed question and see other rows stay stable. |
| UX-027 | BR-017 through BR-022 | Complete the review and save flow using the keyboard in a narrow viewport. |

## Design and validation

- [Clickable prototype](prototype-evaluation.html) uses illustrative responses and an in-memory save for design review. Deployment, live answers, cross-session persistence and full accessibility checks are implementation verification items.
- Chromium prototype checks exercised keyboard entry, question selection, scoring, retry, save and resume, and both canceling and confirming deletion. The review screen showed no horizontal overflow at 320 CSS pixels. The prototype shows three sample questions and overall counts. The full bank and per-category summary are specified for implementation.
- [Owner journey](journey-evaluation.puml) · [Run states](state-evaluation.puml)
- UI/UX Pro Max v2.15.0 informed focus visibility, keyboard navigation and avoiding sticky controls that hide focused content. The design uses the existing Archibot shell and theme.
- Archify companion visuals are pending availability. PlantUML sources are included.
- UX/UI approval pending on this version.
