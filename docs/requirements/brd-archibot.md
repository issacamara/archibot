# BRD: Archibot

## Identity

- Artifact ID: BRD-archibot (version recorded by PR head SHA; this file carries no approval status)
- Owner: sf-business-agent (author); human business gate: repository owner
- Status: Draft for business review (status after the decision lives in the decision comment and PR)
- Purpose: Business requirements for a single-user assistant over the owner's digital copy of DAMA-DMBOK2 (2nd ed.)

## Sources

- Intake result from sf-intake-agent (type:feature, Idea), relayed in the Business phase request. No intake record file exists in the repository (`docs/intake` is absent) and no intake PR is merged. See Approval and questions.
- Owner source requirements: study questions (Appendix A, 10) and practical scenarios (Appendix B, 5), as read by the intake agent.
- Factory revision `a0b00b49b3438a60741c8563c424a0982c2e6a67` (`.factory.json`).
- Skill used: `factory-business-domain-elicitation` (`skills/business-domain-elicitation/SKILL.md`, factory SHA above, catalog `version: git-commit`). Domain bank applied: Generic only (no domain bank fits a personal knowledge assistant); extra probes from the data-sensitivity and copyright angle.

## Related records

- Delivery PR: recorded in the PR body once opened (BR-IDs below are the traceability anchors).
- Models: `use-case-archibot.puml`, `activity-archibot-answer-and-save.puml` plus Archify visual of the activity (see Business models).
- No issue, ADR or UX record exists yet.

## Problem, outcomes and users

Problem: The owner needs reliable, citable answers from DAMA-DMBOK2 across its 11 knowledge areas, and help applying it to practical situations. Searching a long book by hand is slow, and a general-purpose answer that sounds right but is not in the book is a real risk.

User: one person, the owner (single user, personal use). Payer and approver and auditor are the same person. No colleague access.

Outcomes:
1. A study question gets an answer the owner can verify against a cited chapter, section heading and page quickly.
2. A practical scenario gets a recommended first step when the book supports one, and an honest statement when it does not.
3. Useful answers can be kept, and only those.

Without the system today: the owner searches the PDF by hand. Failure cost: wasted time, or acting on advice wrongly attributed to the book.

## Scope and business rules

In scope: one source (the owner's DAMA-DMBOK2 2nd ed. PDF copy), English, all 11 knowledge areas, study mode (explanation, example, reference), practical-scenario mode, saved answers, trial on a computer with internet access.

Exclusions (confirmed at intake): other sources, editions and languages (TOGAF is a candidate for later, not blocking); colleague access; sharing and export; confidential records; automatic retention of full conversations; phone and offline use.

Business rules (confirmed by owner at intake unless marked):
- R1 Every answer cites chapter, section heading and page number of the owner's PDF (fixed page numbers) (BR-002).
- R2 A partial answer states what the book supports and what is left open (BR-005).
- R3 When the book gives no sequence or selection rule, say so (BR-005, BR-013).
- R4 Practical mode: recommend a first step only when the source supports it; ask at most one focused clarification, only when a missing fact matters; say when the book leaves the choice open (BR-004).
- R5 Test and example content uses generic names and fictional values only (BR-009).
- R6 Retain only entries the user selects: question, answer, citation (BR-006).
- R7 An out-of-scope question (not in this book) gets a statement that it is out of scope and no answer; no outside knowledge is used (BR-007).
- R8 Saved entries are kept until the owner deletes them; the owner can delete or edit any entry; no undo and no auto-expiry (BR-006).
- R9 Access is by a private link with no sign-in, as the owner chose; this conflicts with the single-user rule and is carried as risk RK-A and an owner decision to revisit at Architecture (BR-015).
- R10 Availability is best effort; no uptime promise (BR-016).
- R11 Sensitive data gets no special handling (no warning, no redaction); the generic-names rule and retain-only-selected rule are the controls (BR-009).

Edge cases: question spans several knowledge areas (cite each, assumed); passage not found (say so, no invented citation, assumed); user selects nothing (nothing stored); saved entry deletion and editing (owner decision R8); out-of-scope question (owner decision R7).

## Requirements

| ID | Requirement | Priority | Source | ACs |
| --- | --- | --- | --- | --- |
| BR-001 | Answer study questions on any of the 11 DAMA-DMBOK2 knowledge areas. | Must | Intake | AC-001 |
| BR-002 | Each answer cites chapter, section heading and page number of the owner's PDF copy. | Must | Owner (elicitation) | AC-002, AC-016 |
| BR-003 | Study mode offers explanation, example and reference. | Must | Intake | AC-003 |
| BR-004 | Practical mode recommends a first step when supported, asks one focused clarification only when a missing fact matters, and says when the book leaves the choice open. | Must | Intake | AC-004, AC-005 |
| BR-005 | Partial answers separate supported from open; state when the book gives no sequence or selection rule. | Must | Intake | AC-006 |
| BR-006 | The user can save a selected answer (question, answer, citation); nothing else is retained, including full conversations. Entries stay until the owner deletes them; the owner can delete or edit any entry; no undo, no auto-expiry. Expected volume: under 200 entries after a year. | Must | Intake / owner | AC-007, AC-008, AC-017 |
| BR-007 | Answers are based only on the owned DAMA-DMBOK2 2nd ed. PDF, in English. An out-of-scope question gets an out-of-scope statement and no answer; no outside knowledge is used. | Must | Intake / owner | AC-009 |
| BR-008 | Single user, personal use, on a computer with internet access; no phone or offline, no sharing or export. Light use: a few uses a week. See BR-015 for the access-method conflict. | Must | Intake / owner | AC-010 |
| BR-009 | No confidential records; examples and trial inputs use generic names and fictional values. No special handling of sensitive data (no warning, no redaction) beyond this rule and BR-006. | Must | Intake / owner | AC-011 |
| BR-010 | Trial gate: at least 8 of 10 study questions verified correct, each in under 2 minutes; at least 4 of 5 practical scenarios judged helpful with supporting citation. Both must pass. The owner scores once, one attempt per item, no retry. The full trial is repeated each time a new source (for example TOGAF) is added. | Must | Intake / owner | AC-012, AC-013, AC-018 |
| BR-011 | No spending cap for the trial; spend is reported after the trial. A recurring cost ceiling is set by the owner after the trial and then respected. | Should | Intake / owner | AC-014 |
| BR-012 | Before the book text is sent to an external model or stored/indexed in the cloud, the owner's statement on the personal-use terms for their copy is recorded (owner statement, not a legal conclusion). | Must (gate) | Intake risk | AC-015 |
| BR-013 | Never present a plausible action that the book does not state as a DAMA recommendation. | Must | Risk | AC-006, AC-005 |
| BR-014 | The exact edition and printing of the owner's PDF is identified so citations are stable. Not yet given; open item. | Must | Intake risk | AC-016 |
| BR-015 | Access is by a private link with no sign-in, as the owner stated. Conflicts with BR-008 and the colleague-access exclusion: see RK-A. Owner to revisit at Architecture. | Must (as stated, conflict flagged) | Owner (elicitation) | AC-019 |
| BR-016 | Availability is best effort; no uptime promise. | Should | Owner (elicitation) | AC-020 |

## Acceptance criteria

Verification approach: owner-run trial using the 10 Appendix A questions and 5 Appendix B scenarios, scored with the rubric below. The owner confirmed the drafted rubric (A4).

Rubric (confirmed by owner, A4):
- Verified correct: the owner opens the cited passage and the answer's claims match it, with no claim unsupported by it. Partial credit is not counted; an honest "book does not say" counts as correct only if the book indeed does not say.
- Timing: starts at question submission, ends at the owner's verdict, and includes the passage check.
- Helpful scenario: (a) the first step or the open-choice statement is backed by a cited passage; (b) any non-book content is labelled as not from the book (BR-013); (c) at most one clarification, and only on a fact that matters; (d) the owner would act on it or find it a useful starting point.

| ID | Criterion (observable) | BR | Verification |
| --- | --- | --- | --- |
| AC-001 | The 10 agreed Appendix A questions cover all 11 knowledge areas (Q10 pairs Metadata Management and Data Quality) and each returns a book-based answer. Extra questions are optional and not scored unless the owner agrees. | BR-001 | Trial |
| AC-002 | 100 percent of trial answers show a chapter, section heading and page number that exist in the owned PDF; no invented citation. | BR-002 | Owner checks each citation |
| AC-003 | A study question can be answered in each form: explanation, example, reference. | BR-003 | Spot check across the trial |
| AC-004 | Where the book supports a first step, the scenario answer gives it with citation. | BR-004 | Appendix B scenarios |
| AC-005 | Where the book leaves choice open, the answer says so rather than naming a winner; a clarification appears at most once per scenario, only for a fact that changes the answer. | BR-004, BR-013 | Appendix B scenarios 3 and 4 as likely probes |
| AC-006 | A partial answer lists supported and open parts; with no sequence or selection rule in the book, the answer says so. | BR-005, BR-013 | Owner review, including at least one probe where no rule exists |
| AC-007 | Saving an answer stores exactly question, answer and citation. | BR-006 | Save, then inspect stored entry |
| AC-008 | After a session with no save, no question or answer remains stored; unselected content is not retained. | BR-006 | Inspect storage after session |
| AC-009 | An out-of-scope probe gets an out-of-scope statement and no answer content; nothing from outside knowledge. | BR-007 | One out-of-scope probe |
| AC-010 | Trial runs on a computer with internet access; no sharing or export function exists. | BR-008 | Trial record and feature check |
| AC-011 | Trial inputs contain only generic names and fictional values. | BR-009 | Inputs review |
| AC-012 | At least 8 of 10 study questions verified correct, each within 2 minutes (rubric), scored once with one attempt per item and no retry. | BR-010 | Trial scoring sheet |
| AC-013 | At least 4 of 5 practical scenarios judged helpful with supporting citation (rubric), scored once, no retry. | BR-010 | Trial scoring sheet |
| AC-014 | Trial spend is reported after the trial (no cap). Owner states a recurring cost ceiling afterwards (deferred); measured run cost is then at or under it. | BR-011 | Spend report; owner decision |
| AC-015 | The owner statement on personal-use terms (log row A2) is recorded before the trial uses real book text; it covers cloud storage or indexing and sending passages to an external model. | BR-012 | Owner statement recorded in this BRD and the decision comment |
| AC-016 | Every citation shows chapter, section heading and page number matching the PDF page numbers; the exact edition and printing is written down once the owner supplies it. | BR-002, BR-014 | Owner checks each citation against the PDF; edition recorded by owner |
| AC-017 | The owner can delete and edit any saved entry; deleted entries are gone, with no undo and no auto-expiry of kept entries. | BR-006 | Save, edit, delete, inspect storage |
| AC-018 | When a new source is added, the full acceptance trial (AC-012, AC-013) is run again before the source is relied on. | BR-010 | Owner decision record per added source |
| AC-019 | The access method is recorded as private link, no sign-in, with the exposure in RK-A and the owner decision to revisit at Architecture. | BR-015 | Owner decision at Architecture |
| AC-020 | No uptime target is set or measured. | BR-016 | Absence of an SLA in the architecture record |

## KPIs

| KPI | Measurement source | Baseline | Target | Period |
| --- | --- | --- | --- | --- |
| Study accuracy | Trial scoring sheet | None (owner searches the PDF by hand) | at least 8 of 10 verified correct | One trial, one attempt per item |
| Study time per question | Owner timing, submission to verdict | Manual PDF search today; time not yet measured (owner may time a few lookups before the trial to give the baseline a number) | under 2 min each of the 10 | One trial |
| Scenario helpfulness | Trial scoring sheet | None | at least 4 of 5 helpful with citation | One trial |
| Citation validity | Owner check | None | 100 percent of answers show a real chapter, section heading and page number | One trial |
| Unsupported advice labelled | Owner review | None | 0 plausible actions presented as DAMA guidance | One trial |
| Trial spend | Provider billing | None | Reported after trial; no cap | One trial |
| Recurring cost | Provider billing | None | At or below owner ceiling (deferred) | Monthly after trial |
| Repeat trial on new source | Owner decision record | None | Full AC-012/AC-013 trial passed before each new source is relied on | Per added source |
| Usage and volume | Storage inspection | None | Light use: a few uses a week; under 200 saved entries after a year | After one year (expectation, not a pass/fail gate) |
| Retained data | Storage inspection | None | Only selected entries | After each trial session |

Trial results are pending; no KPI value is claimed yet. There is no ongoing success measure beyond the trial (owner). Availability has no KPI (best effort).

## Business models

- Use cases: `docs/requirements/use-case-archibot.puml`
- Core activity: `docs/requirements/activity-archibot-answer-and-save.puml`
- Archify visual (one per phase PR, for the activity): `docs/requirements/activity-archibot-answer-and-save.archify.html`, with source JSON `activity-archibot-answer-and-save.archify.json` and receipts alongside (`*.archify.finalize.json`, `*.finalize-summary.json`, `*.browser-check.json`, `*.delivery.json`). Regenerated against BRD head 7124882; finalize passed all four gates (Archify 3.0.1, showcase).
- Fidelity: the visual shows clarification before retrieval, multi-area citation, out-of-scope and no-passage stops, partial or no-rule answers, save, edit or delete and the link-only access note. It merges the retrieve and answer steps into one node, shows edit and delete as one node (edit keeps the entry), and omits the 'nothing selected' detail beyond a drop branch. The `.puml` sources were not rendered with PlantUML (not installed); the use-case model adds UC-9 and UC-10, which the visual carries as nodes rather than actors.

## Traceability to thresholds

Intake threshold "8 of 10 study questions verified correct in under 2 min each" -> BR-010 -> AC-012, KPI Study accuracy and Study time. Intake threshold "4 of 5 scenarios helpful with citation" -> BR-010 -> AC-013, KPI Scenario helpfulness. Both must pass; either failing fails BR-010. Owner scoring rule: one attempt per item, no retry. The baseline for the time measure is the owner's manual PDF search. Repeat of the full trial on each new source -> BR-010 -> AC-018. Access method -> BR-015 -> AC-019 -> RK-A.

## Risks

| Risk | Affects | Mitigation in requirements |
| --- | --- | --- |
| Plausible action presented as a DAMA recommendation (the assistant fills gaps from general knowledge) | BR-004, 005, 013 | AC-005, AC-006; rubric criterion (b); KPI "Unsupported advice labelled" |
| Invented or wrong citation | BR-002 | AC-002 100 percent check |
| Trial thresholds depend on owner judgment | BR-010 | Rubric above; owner confirms it |
| Copyright or personal-use terms prohibit sending passages to an external model or cloud indexing | BR-012 | Owner states the terms cover it (AC-015). Recorded as the owner's statement, not a legal conclusion; residual risk stays with the owner |
| Edition or printing not yet identified, so citations may not match another copy (page numbers are fixed for the owner's PDF) | BR-002, BR-014 | AC-016; open item |
| Hosting expectation conflicts with factory target (GCP) | BR-008 | Resolved: owner accepts GCP target, no exception (A1) |
| Cost grows past owner expectation; trial has no cap | BR-011 | Spend reported after trial; ceiling set after |
| RK-A Access conflict: the owner chose a private link with no sign-in, yet the BRD says colleagues must not access the app or saved entries. Anyone who has the link can open the app and read or change saved entries; a link is not an identity check and can be forwarded or leak. | BR-008, BR-015, BR-006 | Not decided for the owner. Recorded as stated; owner to revisit at Architecture (options such as sign-in, network restriction or accepting the exposure). Exposure stays visible until then |
| Stored entries contain real confidential details typed by the owner; owner chose no warning and no redaction | BR-006, 009 | Only the generic-names rule and retain-only-selected rule; residual risk accepted by the owner |
| Passing 8/10 on a small sample overstates quality | BR-010 | Accepted: trial sample is the owner's chosen gate |

## Interview and decision log

No interview was available at first draft; recommended answers were applied as assumptions and listed first for the approval gate (operating guide step 6). Entries dated 2026-11-29 were drafted; owner confirmations are dated 2026-11-30. Answered by: sf-business-agent unless noted.

Assumptions still awaiting confirmation: none open except items listed under Approval and questions. Deferred: A9, A10. Owner decisions of 2026-11-30 are marked Confirmed.

| # | Question | Assumed answer | Status | BR-IDs |
| --- | --- | --- | --- | --- |
| A1 | Hosting. | Owner decision: accept the factory GCP target, no exception. Intended use stays single-user (see A16 for the access-method conflict). | Confirmed (owner, 2026-11-30) | BR-008 |
| A2 | Copyright and data flow. | Owner statement: the terms for their copy cover cloud storage or indexing and sending passages to an external model. Recorded as the owner's statement; no legal conclusion is drawn by the factory. | Confirmed (owner statement, 2026-11-30) | BR-012 |
| A3 | Book copy and citations. | Owner: PDF with fixed page numbers. Citations include chapter, section heading and page number. Exact edition and printing not given: stays one open item. | Confirmed (owner, 2026-11-30); edition open | BR-002, BR-014 |
| A4 | Rubric for verified and helpful. | Owner: keep the drafted rubric under Acceptance criteria. | Confirmed (owner, 2026-11-30) | BR-010 |
| A5 | Does approval cover requirements only, with the trial as acceptance gate? | Owner: yes. Approving this BRD approves requirements only; BR-010 is met only by trial results, still pending. | Confirmed (owner, 2026-11-30) | BR-010 |
| A6 | Does "under 2 min each" apply to every question? | Owner: yes, to each of the 10 questions. | Confirmed (owner, 2026-11-30) | BR-010 |
| A7 | Saved entries and out-of-scope handling. | Owner: entries kept until the owner deletes; owner can delete or edit any entry; no undo, no auto-expire. Out-of-scope question: the app says so and answers nothing, no outside knowledge. | Confirmed (owner, 2026-11-30) | BR-006, BR-007 |
| A8 | Covering 11 areas. | Correction by owner: the 10 Appendix A questions already cover all 11 areas (Q10 pairs Metadata Management and Data Quality). My earlier assumption of an extra 11th question was wrong and is removed. The 10 agreed questions are the scored set; extra questions are optional and unscored unless the owner agrees. | Confirmed (owner, 2026-11-30) | BR-001, BR-010 |
| A9 | Cost ceiling. | Trial: no cap, spend reported after. Recurring ceiling stays deferred until after the trial. | Deferred (owner, 2026-11-30) | BR-011 |
| A10 | Next titles for expansion. | TOGAF candidate; deferred, not blocking. | Deferred | None |
| A11 | Volume. | Light: a few uses a week; under 200 saved entries after a year. | Confirmed (owner, 2026-11-30) | BR-006, BR-008 |
| A12 | Baseline today. | The owner searches the PDF by hand; used as baseline for the under-2-minutes measure. | Confirmed (owner, 2026-11-30) | BR-010 |
| A13 | Failure cost. | Low; the owner verifies every answer. | Confirmed (owner, 2026-11-30) | BR-010, BR-013 |
| A14 | Trial scoring. | The owner scores once, one attempt per item, no retry. | Confirmed (owner, 2026-11-30) | BR-010 |
| A15 | Sensitive data. | No special handling: no warning, no redaction. Rely on the generic-names rule and the retain-only-selected rule. | Confirmed (owner, 2026-11-30) | BR-009, BR-006 |
| A16 | Access method. | Private link, no sign-in. Recorded as stated; flagged as risk RK-A and a conflict with BR-008 and the colleague-access exclusion. Owner decision to revisit at Architecture, not decided here. | Confirmed (owner, 2026-11-30); conflict open | BR-015, BR-008 |
| A17 | Trial spend. | No cap; spend reported after the trial. | Confirmed (owner, 2026-11-30) | BR-011 |
| A18 | Ongoing success. | None beyond the trial; repeat the full acceptance trial whenever a new source (for example TOGAF) is added. | Confirmed (owner, 2026-11-30) | BR-010 |
| A19 | Availability. | Best effort, personal tool, no uptime promise. | Confirmed (owner, 2026-11-30) | BR-016 |

Confirmed (by owner at intake, relayed): single user, English only, one edition, 11 areas, citation form, save selected answers, two modes, acceptance thresholds, exclusions, generic names and fictional values, retain only selected entries, computer with internet. Affected: BR-001 to BR-010.

Domain and compliance: no regulated data in scope. The only exposure is copyright and licence terms of the book, covered by the owner statement recorded under BR-012 (no legal conclusion drawn).

## Approval and questions

Business decision: Pending. Scope of approval per owner: requirements only; the trial is the acceptance gate. Human business approval (requirements) must be recorded by the owner on the PR head; no approval is recorded here.

Prerequisite gap (step 1 of the Business agent): the approved intake was not found merged through an intake PR; `docs/intake` does not exist and `origin/development` holds only the bootstrap commit. The owner relayed approval to route to Business, but the GitHub record for this exact intake version is not confirmed. Resolve before relying on this BRD downstream.

Unresolved items for the owner:
1. Exact edition and printing of the PDF (A3, BR-014).
2. Approved intake record in GitHub for this exact intake version (not merged or recorded yet).
3. Access conflict RK-A / A16: link-only access versus the single-user and no-colleague rules. Revisit at Architecture; the exposure is stated in Risks.
4. Recurring cost ceiling after the trial (A9).
5. TOGAF timing (A10; not blocking; a trial repeat is required when it is added).

Resolved by the owner on 2026-11-30: A1 to A8 and A11 to A19 (see log), except the open parts noted. Approval scope: requirements only; the trial is the acceptance gate.

Known gap: if Archify output cannot be produced, the visual is a recorded gap and does not block approval.

## Addendum: service name and free-only dropdowns (#176)

Source: intake [INTAKE-url-free-models v1](../intake/url-and-free-models-intake.md) (issue #174). Skill: factory domain question bank not needed; intake answers cover scope.

| ID | Requirement | Priority | Acceptance criteria |
| --- | --- | --- | --- |
| BR-023 | The application URL shown by Cloud Run contains `archibot`, not `archivist`. Owner-only access stays as it is. | Must | AC-BR023-1: the service URL starts with `https://archibot-`. AC-BR023-2: the owner can sign in and ask a question there; a request without sign-in is refused. AC-BR023-3: saved entries, the index and evaluation history are unchanged. AC-BR023-4: the old `archivist` service is removed after the new one is verified. |
| BR-024 | Model dropdowns offer free models only. This narrows the model choice in BR-017 for dropdowns. | Must | AC-BR024-1: each dropdown lists no paid model, with paid models allowed or not. AC-BR024-2: a saved paid or retired choice stays visible as the current value. |

Not in scope: renaming other `archivist-*` resources; filtering the Settings model card list.

Assumptions to confirm: (1) a paid model can still be chosen with the buttons on the Settings model cards when paid models are allowed; (2) the old URL stops working, with no redirect.
