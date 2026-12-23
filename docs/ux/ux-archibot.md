# UX specification: Archibot

## Identity

- Artifact ID: UX-archibot (version recorded by PR head SHA; this file carries no approval status)
- Owner: sf-ux-ui-agent (author); human UX/UI gate: repository owner
- Status: Draft for UX/UI review (decision lives in the PR decision record)
- Purpose: Screens, journeys, states and verifiable UI criteria for a single-user assistant over the owner's DAMA-DMBOK2 (2nd ed.) PDF

## Sources

- Approved BRD `docs/requirements/brd-archibot.md` (BR-001 to BR-016; PR 2 merged into development, merge commit is the head of `origin/development` at the start of this phase).
- Factory revision `a0b00b49b3438a60741c8563c424a0982c2e6a67` (`.factory.json`).
- Skill `ui-ux-pro-max`: host-installed at `~/.codex/skills/ui-ux-pro-max`, not pinned by the factory, no version metadata; `SKILL.md` sha256 prefix `31bf8bfbaaf6`. Used: `--design-system` search ("personal knowledge assistant citations study reference") and `--domain ux` search ("chat answer loading error empty state delete confirm"). Integrated: documentation-style Swiss Modernism direction, serif reading face, 4.5:1 text contrast, visible focus, `role=alert` for errors, helpful empty states, brief success confirmation. Not adopted: the FAQ landing page pattern (this is a tool, not a landing page) and its accent purple (see Design tokens).
- Prototype pass of `ui-ux-pro-max` (run per its SKILL.md workflow against `prototype-archibot.html`). Skill path `~/.codex/skills/ui-ux-pro-max`, `SKILL.md` sha256 prefix `31bf8bfbaaf6`, no version metadata. Stack: none detected (plain static HTML, no package.json); the `html-tailwind` stack query was used only for generic HTML control guidance and Tailwind classes were not adopted. Commands run from the skill directory with `python3 scripts/search.py` (no `--persist`, nothing written): `"personal knowledge assistant citations study reference" --design-system --density 4 --motion 2 --variance 2 -p Archibot`; `--domain ux` with `"keyboard focus modal dialog"`, `"form label inline error validation"`, `"loading state feedback async"`, `"destructive action confirmation"`, `"focus not obscured"`, `"target size touch"`, `"live region status announce"`; `--stack html-tailwind` with `"button focus contrast label"`; and `references/quick-reference.md` sections 1 to 3 and the accessibility and light/dark parts of `references/pro-rules.md` as the pre-delivery pass.
  - Changed in the prototype: skip-to-main link; `scroll-padding-top` and no sticky UI so focus is never obscured; `aria-busy` on the answer panel and reserved panel height to avoid layout jump while loading (Ask stays disabled during loading); hover, pressed and disabled states with distinct looks, `touch-action: manipulation`, reduced-motion respected; aria-hidden SVG icons beside text on notices so state is not color-only; contextual status announcements that include counts ("Saved. 2 entries in Saved answers."); 375 px layout rules and a scrollable Trial table; the style is now the skill's Minimalism and Swiss Style, with `--variance 2 --motion 2` (no animated reveals).
  - Deviations, with reasons: purple accent #7C3AED rejected (two action colors only, Save primary and Delete destructive). Body text uses #0F172A rather than the skill's blue foreground #1E40AF for long reading text. Control borders use #475569 instead of #BFDBFE, which is about 1.5:1 on white and fails the 3:1 non-text rule; decorative card borders stay light. Google Fonts and GSAP not loaded (the prototype must be offline and dependency-free), so the serif falls back to Georgia if Crimson Text or EB Garamond is not installed. No error summary and no blur validation: the Ask form has one field, so the inline `aria-describedby` error with focus return is used and blur validation would be noisy on free text. Dark mode not built (not requested; the skill asks for light and dark to be designed together, so it is deferred as a decision, see open questions). The skill's mobile touch-target sizes (44 pt, 48 dp) are not applied as web rules; the WCAG 24 px minimum is met and primary buttons are 44 px.
- Visual redesign pass of `ui-ux-pro-max` (same skill path and `SKILL.md` sha256 prefix `31bf8bfbaaf6`, no version metadata; run on the user's request for a more modern look). Commands run from the skill directory, nothing persisted: `scripts/search.py "personal knowledge assistant citations study reference app" --design-system --density 5 --motion 4 --variance 5 -p Archibot` (result: Swiss Modernism 2.0, Knowledge blue palette, Stagger List motion at Standard); `--domain style "modern minimal professional tool"`; `--domain typography "academic modern readable sans"` (Academic/Research: Crimson Pro headings, Atkinson Hyperlegible body); `--domain color "productivity knowledge tool dark"` (used for the dark token pairing: Developer Tool dark surface values); `--domain product "sidebar app shell dashboard navigation"` (0 results, no database match, so the app shell is my own choice, not skill output); `--domain ux` with `"dark mode contrast theme toggle"`, `"toast notification dismiss"`, `"skeleton loading shimmer"`; `--stack html-tailwind` with `"app shell sidebar layout responsive"` and `"dark mode semantic tokens"` (applied as principles only: semantic tokens, responsive layout; no Tailwind).
  - Changed: sidebar app shell on desktop that collapses to a top bar below 860 px; light and dark themes from one semantic token set (follows the system, with a toggle, nothing persisted); Crimson Pro and Atkinson Hyperlegible named first in offline font stacks, falling back to local serif and system sans; layered surfaces, soft shadows and 8 to 12 px radii; segmented mode control; answer card with a distinct citation card; skeleton loading with `aria-busy`; toasts (auto-dismiss after 5 s, dismiss button, announced in a status region) for save, edit, delete and copy; illustrated empty states; trial progress meters; an id clash fixed so opening `#ask` no longer scrolls to and focuses the Ask button. All states, mock triggers and accessibility behaviour are unchanged.
  - Deviations, with reasons: Swiss Modernism 2.0 asks for flat, shadow-free surfaces; soft shadows were kept because the user asked for a more modern, layered look, and borders still separate surfaces. Purple accent #7C3AED still rejected (one primary hue, plus destructive and success semantics). Dark primary is a lighter blue (#8FB0FF) and dark text colors were chosen for 4.5:1 or better; they are not the skill's values, which were not given for this product's dark theme. Control borders stay at 3:1 or better (#64748B light, #8190A8 dark) rather than the skill's pale border; decorative card borders stay pale. No web fonts or GSAP stagger: offline and dependency-free, so only CSS transitions of 150 to 250 ms and a short entry animation are used, all disabled under `prefers-reduced-motion`. The app shell is not skill-derived (no match). The theme is not persisted by design.
  - Verified here with headless Chrome: the page loads with no errors, light and dark render, and a scripted run passed the empty-question message, full, out-of-scope, no-passage, error and retry, clarification and partial states, save with toast and count, edit validation, delete confirmation and removal, and the 15-row trial. Not verified: contrast ratios were chosen from token values but not measured with a tool, no screen reader or keyboard-only pass, no narrow-width or dark screenshots of every state, no check of the actual fonts (fallbacks were rendered).
- Skill `archify` 3.0.1 (host-installed) for the visual; PlantUML not installed, so `.puml` sources were not rendered with PlantUML.

## Related records

- Phase PR: recorded in the PR body. BR-IDs trace through the UX-IDs below. No issue or ADR exists yet.
- Journey source: `docs/ux/journey-archibot-ask-and-keep.puml`
- State sources: `docs/ux/state-archibot-answer-panel.puml`, `docs/ux/state-archibot-saved-entry.puml`
- Clickable prototype: `docs/ux/prototype-archibot.html` (single self-contained static file, no network, mock data only, keyboard operable). Open it directly in a browser; the banner at its top explains how to trigger each state (words `outside`, `missing`, `fail`, `scenario`/`clarify`).
- Archify visual (one for this phase): `docs/ux/state-archibot-answer-panel.archify.html` with `.archify.json` and receipts (`.archify.finalize.json`, `.finalize-summary.json`, `.browser-check.json`, `.delivery.json`) in the same directory.

## Applicability

The product has a user interface: a responsive web app used on a computer with internet access (BR-008). Phone and offline are out of scope, so no mobile-specific design or offline state is specified; the layout must still not break below 1024 px wide (no horizontal scroll at 320 px, as a floor). A clickable prototype (`docs/ux/prototype-archibot.html`) covers the Ask, Saved answers and Trial screens and the states below, with invented content only. It is a UX aid, not production code: no stack, styling system or storage is implied, and its data lives in the page until reload. Remaining gap: it has not been exercised in an interactive browser session or with the owner (see Validation).

## Sources and users

User: one person, the owner. Access is by a private link with no sign-in (BR-015; risk RK-A open for Architecture). Consequence for UX: there are no login, account, sharing, export or user-switching screens, and none must be added. Light use (a few sessions a week), under 200 saved entries after a year (BR-006), so list pagination, search and sorting are not needed; a single scrolling list, newest first, suffices.

Constraints from the BRD that shape the UI: every answer carries a citation (BR-002); the app must say "not in the book" rather than guess (BR-005, BR-007, BR-013); only selected answers are retained (BR-006); inputs and examples use fictional values (BR-009); the owner verifies each answer against their own PDF, so the citation must be easy to read and copy (BR-010).

## Journeys and navigation

Source: `docs/ux/journey-archibot-ask-and-keep.puml`. Primary task: ask, verify, optionally keep. Secondary: review, edit, delete saved answers.

Navigation: three top-level destinations in one header, "Ask" (default, entry point), "Saved answers" (with count) and "Settings" (model choices, added by issue #98 for BR-017) and "Evaluations" (setup, progress and history, added by issue #99 for BR-017, BR-019, BR-020 and BR-022). Plus one optional destination, "Trial", only for the BR-010 trial (see UX-019). No other pages. Each destination has its own URL so browser Back and reload work; the Ask screen keeps nothing across reload (BR-006), so reload returns to the empty state.

Entry: the private link opens Ask. Exit: closing the tab; no logout exists and none is shown.

## Screens and interactions

### Screen A: Ask (default)

Layout (desktop, single column, reading width about 70 characters):
1. Header: product name, nav (Ask, Saved answers (n)).
2. Mode switch: two options, Study and Scenario, as a labelled radio group (UX-003). Study shows a second control, Form: Explanation, Example, Reference (UX-005).
3. Question box: multi-line text area with a visible label ("Your question" or "Your scenario"), one primary button "Ask". Enter inserts a newline; Ctrl or Cmd+Enter submits.
4. Answer panel (live region), below the question box, showing the state from the state machine.
5. Answer content when answered: answer text; for partial answers two labelled blocks "What the book supports" and "What the book leaves open" (UX-007); a citation line "DAMA-DMBOK2, chapter N, section heading, page P" with a Copy citation button (UX-006); the "Save answer" button (UX-008). Content not from the book, if the scenario mode ever shows any, sits in a block labelled "Not from the book" (BR-013, UX-013).

Interactions: mode change before asking only; changing mode after an answer keeps the answer shown until a new question is submitted. Asking a new question replaces the answer panel.

### Screen B: Saved answers

A list, newest first. Each row: question, answer text (collapsed to a few lines with "Show more"), citation, buttons "Edit" and "Delete" (UX-015). Empty state: "No saved answers yet. Save an answer from the Ask screen." with a link to Ask. Editing is inline in the row (UX-016). Delete opens a confirmation dialog (UX-017).

### Screen D: Settings and the Ask model control (BR-017, UX-021 to UX-027; issue #98)

Implemented in `web/src/screens/SettingsScreen.tsx` and `AskScreen.tsx` against `/api/settings`, `/api/models` and `/api/models/refresh`. Settings shows separate default answer and judge model selects, an explicit "Allow paid models" opt-in (off by default), a searchable model list with provider, price per million tokens, context length, Free or Paid, New, Price changed and Unavailable tags, Free / Paid / All filters, a Favorite toggle, a Free fallback toggle (available models with a known zero price only), a manual "Refresh model list" and "Save settings". Saving sends `If-Match` with the settings version; a stale version (412) keeps the local edits and offers "Keep my edits and continue" or "Discard and reload"; a rejected save (422) shows the server message. Paid or unavailable choices are disabled with a text reason. Favorites group first.

Ask gains an "Answer model" select (owner only; hidden when settings or the catalog cannot be loaded) that starts at the saved default, groups favorites first, disables paid models without opt-in, and offers "Automatic (free models)" which sends no `answer_model`. A saved default that is no longer available falls back to automatic with a visible note. Every result that requested a model states "Answered by X", or "Fallback used. Answered by X instead of Y because ..." with the reason, or that no model was called. A 429 states the UTC reset time from `Retry-After` and hides Retry; a 422 asks for another model and keeps the question. The control and Settings are operable by keyboard at 375 px with text (not colour) distinguishing states. Source: `docs/ux/state-archibot-settings.puml` (PlantUML only; Archify is not installed here, recorded as a known gap).

### Screen E: Evaluations setup, progress and history (BR-017, BR-019, BR-020, BR-022, UX-021, UX-023, UX-024, UX-026, UX-027; issue #99)

Implemented in `web/src/screens/evaluation/` against `/api/evaluation/questions`, `/api/settings`, `/api/models` and `/api/evaluations`. Reaching the three screens is through a fourth nav destination, "Evaluations", at `/evaluations` (history), `/evaluations/new` (setup) and `/evaluations/{id}` (progress). The single-run review and report are Screen F (issue #100).

- **History.** Newest first: start time, state in words, "N of M complete", a progress bar, the answer and judge model and bank version, Open or Watch progress, and Delete for finished runs only. A notice says one run is active when it is. "Show older runs" follows the cursor. Delete opens a confirmation that names the run and says it is permanent; Cancel is the default focus and returns to the Delete button, confirming removes the row and focuses the heading, and a 404 counts as already deleted. An empty history points to New run.
- **Setup.** Answer and judge model selects start at the Settings defaults (favorites first, paid and unavailable models disabled with a text reason). The 70 questions are grouped by category: one "Select all in Category (n of m selected)" checkbox per category, a "Show Category" disclosure for the individual questions, a "Select all 70 questions" checkbox, a polite live count and an action labelled "Run N questions" that is disabled with zero. Selection survives collapsing. Start sends the bank version, the selection in bank order and both models with an Idempotency-Key kept for an unchanged retry, then opens the run.
- **Progress.** The heading "Status: State" and an "N of M complete" line update by polling every 3 seconds (paused while the tab is hidden, refreshed on return or reconnect, stopped once the run is terminal). A visually hidden status region announces state and count changes without moving focus; a lost connection keeps the last view with the notice "Connection lost" and recovers by itself. Controls follow the state: Pause (queued, running, waiting), Resume (paused), Cancel run (any active state, behind a confirmation whose default is "Keep running"), "Retry failed questions" and a per-question Retry (completed with errors). A waiting run states the UTC reset time and the local equivalent, says it resumes by itself and offers no early resume. Each question lists its stage or outcome in words; parked or failed questions give the reason in a sentence; cancelled runs list unfinished questions as "Not processed (run cancelled)".
- **Errors.** 403 "Only the owner can use evaluations", 404 "That run no longer exists" with a way back, 409 and 422 show the server message (both use the `validation` error code, so the HTTP status decides), 412 "The data changed elsewhere" (used by review in #100), 429 states the 00:00 UTC reset with the Retry-After estimate, 503 not_ready "The book index is not ready yet". Selection and the chosen models are kept after a refused start.
- **Accessibility.** Keyboard operation of every control at 375 px, visible focus, text for every state, dialogs return focus, no horizontal scrolling, and no serious axe violations (Chromium tests in `tests/e2e/test_evaluations.py`). Source: `docs/ux/state-archibot-evaluation-run.puml` (PlantUML only; Archify is not installed here, recorded as a known gap).

### Screen F: Single-run review and report (BR-018, BR-020, BR-021, UX-022, UX-025, UX-026, UX-027; issue #100)

Implemented in `web/src/screens/evaluation/` (`ReportView.tsx`, `EvaluationReview.tsx`, `ItemDetail.tsx`, `ReviewForm.tsx`, `useReviewSave.ts`) against `GET /api/evaluations/{run}`, `GET /api/evaluations/{run}/items/{question}` and `PATCH .../review`. The report is a section of the run page `/evaluations/{id}`; each question with something to review links to `/evaluations/{id}/items/{question}` (no trailing slash: the server redirects those before the owner check).

- **Report.** Overall pass rate with its denominator ("6 of 7"), coverage ("7 of 10 decided"), average score and counts of passes, fails and pending; the same for each category and each actual answer model (a group with no saved answer is "No answer saved"); agreement between the judge and the owner over the questions where both gave pass or fail; response types (answer, refusal, clarification) stated as not grades; fallback events, critical failures and execution errors by reason (kept apart from grades); usage and known cost with the attempts of unknown cost counted separately; and the models, bank version and index version. A rate whose denominator is zero reads "Not available", never 0%. Pending, failed and unprocessed questions lower coverage.
- **Rounding.** Scores show one decimal for display only; pass or fail uses the exact score. A failing score that rounds onto the pass line reads "80.0 (exact 79.9999999)" with Fail and its reason beside it ("Overall score below 80"), in the question rows, the review and a note above the question list.
- **Review.** Per question: the question, the answer as plain text (never rendered markup), response type, requested and actual model with any fallback and its reason, the citations, the retrieved passages in rank order with their scores (the run saves passage ids and scores only, and says so), attempts that stopped on an error, then the automated assessment (outcome, exact and displayed score, reasons, critical flags, each criterion with its weight, adjusted weight, exclusion reason and justification, judge model, judge flags) as its own section. "Your review" states the saved final verdict and whether it comes from your verdict or the automated outcome, repeats the automated outcome, shows the rubric, suggested pages, case type and expected outcome as review references (not sent to the answer model), then a Pass, Fail or "No verdict (use the automated outcome)" radio group and a note (10 000 characters). Previous and Next move through the questions that have something to review.
- **Autosave.** A verdict saves at once and a note about 0.8 s after typing stops, on leaving the note, when the tab is hidden and when the screen is left. One request runs at a time; edits made meanwhile are sent after it. The status line says Saving, Saved, Unsaved changes, or why not. `If-Match` carries the review version. 412: edits are kept and "Keep my edits and continue" re-reads the item and resends on the new version, or "Discard and reload". 422 and 400: the server message is shown, edits kept, "Retry save". 403 and 404: the message, edits kept, no retry. 429: the reset time and Retry save. An unknown outcome (network, 5xx, 408, 425, 503) says "Not confirmed" and keeps the exact request for an identical immediate retry only; any other attempt first re-reads the item, and a 412 on the identical retry that finds the owner's edits already on the server counts as saved. Closing the tab with unsaved edits asks first.
- **Waiting and parked questions.** A question still being processed refreshes every 3 seconds (paused while the tab is hidden, never replacing what the owner typed). A parked or failed question shows its reason, "not graded", and points to Retry on the run page. A cancelled run's unprocessed question says so.
- **Errors.** Same wording as Screen E: 403 owner only, 404 "That question or run no longer exists", 409/412/422 by status, 429 reset time, 503 index not ready.
- **Accessibility.** Native radios, labels and `disabled` attributes, one tab stop for the radio group, a polite save status, visible focus, no horizontal scrolling at 375 px, and no serious axe violations (Chromium tests in `tests/e2e/test_reviews.py`). Source: `docs/ux/state-archibot-evaluation-review.puml` (PlantUML only; Archify is not installed here, recorded as a known gap).

### Screen C: Trial (optional, BR-010)

A scoring sheet for the owner-run trial: 10 study questions and 5 scenarios listed, each with fields for verified (yes or no), seconds taken, and for scenarios helpful (yes or no) plus a note; a computed summary against 8 of 10 and 4 of 5. One attempt per item, no retry: once a verdict is recorded it is locked (UX-019). Whether this is built in the app or kept as an external sheet is an open decision for the human (the BRD does not require an in-app sheet); the criterion applies only if built.

### Design tokens (starting point, to be confirmed at Architecture/implementation)

Style: Swiss Modernism 2.0 reduced to a quiet reading tool. Typeface: Crimson Text or EB Garamond for answer text, a system sans for controls. Colors from the skill's recommendation: primary #1E3A8A on #F8FAFC background, muted text #475569, border #BFDBFE, destructive #DC2626. Deviation: the skill's accent #7C3AED is not used; Save uses the primary color and Delete the destructive color, so only two action colors exist. Contrast of every text and control pair must be checked at implementation (UX-020). Light and dark both supported by the skill; dark is not required (not asked for) and is deferred.

## States and recovery

Sources: `docs/ux/state-archibot-answer-panel.puml` (Ask), `docs/ux/state-archibot-saved-entry.puml` (saved entry). The Archify visual is of the Ask answer panel.

| State | What the owner sees | Recovery or next action |
| --- | --- | --- |
| Idle (empty) | Short purpose line, three example prompts with fictional values, enabled Ask button | Type or click an example (fills the box, does not submit) |
| Loading | Ask button disabled with "Searching the book", question kept visible, spinner with text, no answer content yet | Wait; no cancel is required for light use (open item) |
| Clarifying | One focused question from the assistant, one reply box, "Continue" | Reply once; no second clarification is asked |
| Out of scope | Notice: "This is not covered by the book, so no answer is given." No answer text, no Save, no citation | Ask a new question |
| No passage | Notice: "No passage was found for this in the book." No answer, no citation, no Save | Rephrase or ask a new question |
| Answered (full) | Answer, citation line, Save answer | Save, copy citation, or ask again |
| Answered (partial) | Supported and Open blocks; when no sequence or selection rule exists, the line "The book gives no sequence or rule for this." appears | Same as full |
| Error | Alert: "Something went wrong. Your question is kept." and Retry | Retry; text remains editable |
| Saved | Brief status "Saved to Saved answers", Save button replaced by "Saved" (disabled) | Open Saved answers or ask again |
| Cleared | Panel empty again; nothing stored | none |
| Saved list empty | Message and link to Ask | Go to Ask |
| Editing entry | Row fields become editable, "Save changes" and "Cancel" | Cancel restores the stored text |
| Confirm delete | Dialog: "Delete this entry permanently? This cannot be undone." with Cancel (default focus) and Delete | Cancel closes with no change |
| Deleted | Row removed, status "Entry deleted" | none (no undo, BR-006) |

Validation: an empty or whitespace-only question keeps Ask enabled but shows an inline message "Enter a question" next to the box (not at page top), and focus returns to the box. Editing an entry with an empty question or empty answer is refused with an inline message; citation is shown read-only text in the edit form unless the owner decides it is editable (open question), because an edited citation could break BR-002.

## Accessibility

Target: WCAG 2.2 AA for a desktop web app.
- Keyboard: every function reachable by Tab in reading order (nav, mode, form, question, Ask, answer actions, list actions); no keyboard trap; visible focus ring of at least 3:1 contrast on every control; Ctrl or Cmd+Enter submits; Escape closes the delete dialog.
- Semantics: one `h1` per screen; nav landmark; form controls with visible labels (no placeholder-only labels); mode as `radiogroup`; buttons are `button` elements; the answer panel is `aria-live="polite"` and errors use `role="alert"`; the status messages "Saved" and "Entry deleted" are announced.
- Dialog: delete confirmation is a modal dialog, focus moves in on open, is trapped inside, and returns to the Delete button's row on close.
- Contrast: text 4.5:1, large text and UI components 3:1; state is never carried by color alone (the out-of-scope and error notices carry text and an icon with a text alternative).
- Reading: base font size 16 px or larger, line height about 1.5, text resizable to 200 percent without loss; respects `prefers-reduced-motion` (spinner is replaced by static text).
- Target size: controls at least 24 by 24 CSS px, primary buttons at least 44 px high.
- Task checks (at implementation): keyboard-only completion of ask, save, edit, delete; screen reader announcement of state changes; automated axe or Lighthouse run with no serious violations.

## UI acceptance criteria

Prototype trace: the prototype demonstrates UX-001 to UX-005 (empty state, fictional examples, mode and form, empty-question message), UX-006 to UX-008 and UX-010 to UX-014 (loading, full and partial answers with citation, out of scope, no passage, one clarification, error with retry, Save), UX-015 to UX-017 (empty list, edit, permanent-delete confirmation) and UX-019 (locked trial verdicts). It does not demonstrate UX-009 (no storage by design, only that reload empties the page), UX-018 (time-based retention), UX-020 (to be verified on the real build), or UX-005's differing real answer content (mock text only).

| ID | Criterion (observable) | BR | Evidence |
| --- | --- | --- | --- |
| UX-001 | Opening the private link shows the Ask screen with an empty state, a purpose line and no sign-in, account, sharing or export control. | BR-008, BR-015 | Manual check, DOM scan for such controls |
| UX-002 | The example prompts use only fictional names and values, and clicking one fills the question box without submitting. | BR-009 | Content review; click test |
| UX-003 | A Study/Scenario mode switch is present before asking, keyboard operable, and the chosen mode is visible after the answer. | BR-001, BR-004 | Manual and keyboard test |
| UX-004 | Ask submits the question; an empty question shows an inline message and does not call the service. | BR-001 | UI test |
| UX-005 | In Study mode the owner can request each form (Explanation, Example, Reference) and the answer is shown in the chosen form. | BR-003 | UI test, one question per form |
| UX-006 | Every shown answer includes a citation line with chapter, section heading and page number, and a working Copy citation control; no answer is shown without one. | BR-002, BR-014 | UI test across the trial answers; owner check against the PDF |
| UX-007 | A partial answer shows "What the book supports" and "What the book leaves open" as separate labelled blocks; when the book gives no sequence or selection rule, that is stated in words. | BR-005, BR-013 | UI test with a partial-answer and a no-rule probe |
| UX-008 | Save answer stores exactly question, answer and citation, shows a confirmation announced to assistive tech, and the button becomes "Saved". | BR-006 | Save then inspect the stored entry |
| UX-009 | With no Save, reloading, asking a new question or leaving the page leaves no question or answer stored and the Ask screen returns to empty. | BR-006 | Inspect storage after a session |
| UX-010 | While a question is processing the question stays visible, Ask is disabled, and a text loading indicator is shown; the panel never shows partial answer text as final. | BR-001 | UI test with delayed service |
| UX-011 | Out-of-scope and no-passage results show a plain notice, no answer text, no citation and no Save control. | BR-007, BR-002 | UI test with an out-of-scope and a no-passage probe |
| UX-012 | In Scenario mode at most one clarification is shown per scenario, before any answer; after the owner replies, no further clarification appears. | BR-004 | UI test, Appendix B scenarios |
| UX-013 | Any content not stated by the book is shown in a block labelled "Not from the book" and is never styled as a DAMA recommendation or given a book citation. | BR-013 | Owner review of scenario answers |
| UX-014 | On a service error an alert is announced, the question text is kept, and Retry resubmits it. | BR-001 | UI test with forced failure |
| UX-015 | Saved answers lists entries newest first, each with question, answer, citation, Edit and Delete; an empty list shows a message and a link to Ask. | BR-006 | UI test with 0, 1 and many entries |
| UX-016 | Edit changes question or answer in place; Cancel restores stored text; empty values are refused with an inline message; the changed entry still carries its citation. | BR-006, BR-002 | UI test; stored entry inspected |
| UX-017 | Delete requires a confirmation that states the deletion is permanent and cannot be undone; Cancel is the default focus; after confirming, the entry is gone and no undo is offered. | BR-006 | UI test; storage inspected |
| UX-018 | No saved entry expires or is removed except by the owner's confirmed delete. | BR-006 | Storage inspection after elapsed time (trial period) |
| UX-019 | If a Trial screen is built, a verdict once recorded for an item is locked (no retry), and the summary shows pass only when at least 8 of 10 study items are verified correct within 2 minutes and at least 4 of 5 scenarios are helpful. | BR-010 | UI test with synthetic scores |
| UX-020 | All screens meet the Accessibility section: keyboard-only completion of ask, save, edit and delete; 4.5:1 text contrast; visible focus; dialog focus handling; no serious automated accessibility violations. | BR-008, BR-006 | Keyboard walkthrough; axe or Lighthouse report |

Coverage: BR-001 to BR-010, BR-013 to BR-015 have UX criteria. BR-011 (spend), BR-012 (owner personal-use statement before real book text), BR-016 (best-effort availability) have no UI surface. BR-012 is a process gate before the trial, not a screen; no uptime indicator is shown for BR-016.

## Validation and approval

Validation performed here: PlantUML sources written and cross-checked against the BRD activity and the UX-IDs; the Archify visual passed `validate`, `deliver`, `check` and `browser-check` (Archify 3.0.1). Not done: no PlantUML render (not installed), no perceptual review of the Archify visual (finalize recommends checking route crossings), no user task observation with the owner, no interactive browser test of the prototype (the review pane could not script a local file; only JavaScript syntax was checked and the file was confirmed free of external URLs), no contrast or screen reader test (no UI exists yet). These are checked at implementation and QA through UX-020.

Approval: Pending. The human UX/UI gate records the decision against the PR head SHA.

## Open questions

1. Owner: review the clickable prototype (`prototype-archibot.html`) and say whether the layout, wording and states are acceptable; confirm the gap that it is mock-only and untested with real answers.
2. Owner: is the Trial scoring sheet (UX-019) built in the app or kept outside it? Default assumed: outside, UX-019 then not applicable.
3. Owner: is the citation editable in a saved entry, or read-only? Default assumed: read-only (protects BR-002).
4. Owner: is a cancel control during Loading needed? Default assumed: no (light use).
5. Owner: dark mode wanted? Default assumed: no.
6. Architecture: private-link access with no sign-in conflicts with the single-user rule (RK-A); no UX element is added for it. BR-014 (PDF edition and printing) is still unknown and affects the citation line format.
7. `ui-ux-pro-max` has no pinned version here; the human decides whether recording its file hash is acceptable.

## Addendum: free-only model dropdowns (#176)

- **UX-028** (BR-024). The Settings default answer and judge selects, the Ask "Answer model" select and the evaluation Setup selects list free models only. Favorites group first and contain free models only. Ask keeps "Automatic (free models)".
- The current value stays listed when it is paid or retired, with its price or "unavailable" text, so the select never changes a saved choice on its own.
- This replaces "paid models shown disabled" in Screens D and E for dropdowns. The Settings model card list, its filters and the paid opt-in are unchanged. No new screen, so no new diagram.
