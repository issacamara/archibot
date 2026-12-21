import type { EvaluationItem } from "../../api/client";
import { IconWarn } from "../../layout/icons";
import { outcomeText } from "./evalText";
import { NOTE_PAUSE_MS, useReviewSave, type SaveStatus } from "./useReviewSave";

export const NOTE_MAX = 10000;

function statusText(s: SaveStatus): string {
  switch (s.kind) {
    case "saving":
      return "Saving...";
    case "saved":
      return "Saved.";
    case "pending":
      return "Unsaved changes. They save when you pause typing or leave the note.";
    case "unsure":
      return "Not confirmed. The save may or may not have gone through. Your edits are kept.";
    case "refused":
      return `Not saved. ${s.message} Your edits are kept.`;
    case "blocked":
      return `Not saved. ${s.message} Your edits are kept on this page.`;
    case "conflict":
      return "Not saved. This review changed elsewhere. Your edits are kept.";
    default:
      return "All changes saved.";
  }
}

const FINAL_SOURCE = (owner: string | null) => (owner ? "your verdict" : "automated outcome");

/** Owner review of one item: verdict and note with autosave and conflict recovery (UX-022). */
export function ReviewForm({
  runId,
  item,
  onItem,
}: {
  runId: string;
  item: EvaluationItem;
  onItem: (item: EvaluationItem) => void;
}) {
  const { state, setVerdict, setNote, saveNow, keepEdits, discard } = useReviewSave(
    runId,
    item.question_id,
    item.review,
    onItem,
  );
  const { review, draft, status } = state;
  const q = item.question;
  const conflict = status.kind === "conflict";
  const working = conflict && status.working;
  const verdictId = (v: string) => `verdict-${v}`;
  const pick = (value: "pass" | "fail" | null, label: string, id: string) => (
    <label className="check" htmlFor={id}>
      <input
        id={id}
        type="radio"
        name="verdict"
        checked={draft.verdict === value}
        onChange={() => setVerdict(value)}
      />
      {label}
    </label>
  );

  return (
    <section className="card" aria-labelledby="item-review">
      <h2 id="item-review" style={{ marginTop: 0 }}>
        Your review
      </h2>
      <p>
        Final verdict (saved):{" "}
        <strong>{review.final_verdict ? outcomeText(review.final_verdict) : "Not decided"}</strong>
        {review.final_verdict
          ? ` from ${FINAL_SOURCE(review.verdict)}.`
          : ". The automated outcome is not a pass or fail yet, so set your verdict."}
      </p>
      <p className="hint">
        Automated outcome: {outcomeText(review.automated)}. Your verdict, when you set one, wins in
        the final verdict. The automated assessment above is kept either way.
      </p>

      <div className="refs">
        <h3>Review references</h3>
        <p className="hint">
          The rubric and pages below are for your review only. They were not sent to the answer
          model.
        </p>
        <p>
          <strong>Rubric:</strong> {q.rubric}
        </p>
        <p>
          <strong>Suggested pages:</strong> {q.printed_pages.join(", ")}
        </p>
        {q.expected_outcome && (
          <p>
            <strong>Expected outcome:</strong> {q.expected_outcome}
          </p>
        )}
        {q.case_type && (
          <p>
            <strong>Case type:</strong> {q.case_type}
          </p>
        )}
      </div>

      <fieldset className="verdict" disabled={working}>
        <legend>Your verdict</legend>
        {pick("pass", "Pass", verdictId("pass"))}
        {pick("fail", "Fail", verdictId("fail"))}
        {pick(null, "No verdict (use the automated outcome)", verdictId("none"))}
      </fieldset>

      <label htmlFor="review-note">Your note</label>
      <textarea
        id="review-note"
        value={draft.note}
        maxLength={NOTE_MAX}
        aria-describedby="note-hint"
        readOnly={working}
        onChange={(e) => setNote(e.target.value)}
        onBlur={saveNow}
      />
      <p className="hint" id="note-hint">
        {draft.note.length} of {NOTE_MAX} characters. Notes save about {NOTE_PAUSE_MS / 1000}{" "}
        seconds after you stop typing; verdicts save at once.
      </p>

      <p
        className={status.kind === "idle" || status.kind === "saved" ? "hint" : "save-state"}
        role="status"
        aria-live="polite"
      >
        {statusText(status)}
      </p>

      {conflict && (
        <div className="notice err" role="alert">
          <IconWarn />
          <div>
            <strong>The data changed elsewhere.</strong> Your edits are kept here. Choose whether to
            keep them on top of the newer review or to drop them.
            {status.failed && <p className="field-err">{status.failed}</p>}
            <div className="row">
              <button type="button" className="primary" disabled={working} onClick={keepEdits}>
                {working ? "Working..." : "Keep my edits and continue"}
              </button>
              <button type="button" disabled={working} onClick={discard}>
                Discard and reload
              </button>
            </div>
          </div>
        </div>
      )}
      {(status.kind === "unsure" || status.kind === "refused") && (
        <div className="row">
          <button type="button" className="primary" onClick={saveNow}>
            Retry save
          </button>
        </div>
      )}
    </section>
  );
}
