import type { Attempt, EvaluationItem, ItemScore } from "../../api/client";
import { PASS_LINE, countText, errorText, humanize, outcomeText, scoreText } from "./evalText";
import { Notice } from "./parts";

/** The newest saved answer that did not stop on an error, as the server uses for evidence. */
export const latestAnswer = (item: EvaluationItem): Attempt | undefined =>
  [...item.attempts].reverse().find((a) => a.stage === "answer" && !a.error_kind);

const latestJudge = (item: EvaluationItem): Attempt | undefined =>
  [...item.attempts].reverse().find((a) => a.stage === "judge" && !a.error_kind && a.assessment);

const num = (v: number, digits = 3) => v.toFixed(digits);

/** Which model answered, and any fallback, in words (BR-018). */
function ModelLine({ a, who }: { a: Attempt; who: string }) {
  const actual = a.actual_model ?? "no model answered";
  const fell = a.actual_model && a.actual_model !== a.requested_model;
  return (
    <p className="hint">
      {who} requested: {a.requested_model}. {fell ? "Fallback used. " : ""}Answered by {actual}
      {a.actual_model_version ? ` (version ${a.actual_model_version})` : ""}.
      {a.fallback_reasons?.length ? ` Reason: ${a.fallback_reasons.join("; ")}.` : ""}
    </p>
  );
}

/** Question, answer, citations and retrieved passages of one item. Model output is plain text. */
export function EvidenceCards({ item }: { item: EvaluationItem }) {
  const answer = latestAnswer(item);
  const stopped = item.attempts.filter((a) => a.error_kind);
  return (
    <>
      <section className="card" aria-labelledby="item-question">
        <h2 id="item-question" style={{ marginTop: 0 }}>
          Question
        </h2>
        <p className="qtext">{item.question.question}</p>
        <p className="hint">
          Category {item.question.category}, {item.question.mode} mode.
        </p>
      </section>

      <section className="card" aria-labelledby="item-answer">
        <h2 id="item-answer" style={{ marginTop: 0 }}>
          Answer
        </h2>
        {answer ? (
          <>
            <p className="hint">
              Response type: <strong>{humanize(answer.response_type ?? "unknown")}</strong>. A
              response type is not a grade.
            </p>
            {answer.text ? (
              <p className="answer-text">{answer.text}</p>
            ) : (
              <p className="hint">The response has no text.</p>
            )}
            <ModelLine a={answer} who="Answer model" />
            <h3>Citations in the answer</h3>
            {answer.citations?.length ? (
              <ul className="plain" aria-label="Citations in the answer">
                {answer.citations.map((c) => (
                  <li key={c}>{c}</li>
                ))}
              </ul>
            ) : (
              <p className="hint">This response has no citations.</p>
            )}
            <h3>Retrieved passages</h3>
            {answer.retrieved?.length ? (
              <>
                <ol className="plain" aria-label="Retrieved passages in rank order">
                  {answer.retrieved.map((r, n) => (
                    <li key={r.passage_id}>
                      Rank {n + 1}: {r.passage_id}, similarity {num(r.score)}
                      {answer.citations?.includes(r.passage_id) ? ", cited in the answer" : ""}
                    </li>
                  ))}
                </ol>
                <p className="hint">
                  The run saves passage ids and scores against book index{" "}
                  {answer.index_version ?? item.evidence?.index_version ?? "unknown"}. Passage text
                  is read from that index when judging and is not stored with the answer.
                </p>
              </>
            ) : (
              <p className="hint">No passages were retrieved for this answer.</p>
            )}
          </>
        ) : (
          <p className="hint">No usable answer has been saved for this question yet.</p>
        )}
        {stopped.length > 0 && (
          <>
            <h3>Attempts that stopped on an error</h3>
            <ul className="plain" aria-label="Attempts that stopped on an error">
              {stopped.map((a, n) => (
                <li key={n}>
                  {humanize(a.stage)} attempt with {a.requested_model}: {errorText(a.error_kind!)}
                </li>
              ))}
            </ul>
          </>
        )}
      </section>
    </>
  );
}

const asText = (v: unknown) => (typeof v === "string" ? v : undefined);

/**
 * The judge's assessment. The automated outcome is shown on its own and never merged with the
 * owner's verdict. Rounding is displayed honestly: the failure reason sits next to the score,
 * so 79.9999999 reads "80.0 (exact 79.9999999)" with Fail and its reason.
 */
export function AssessmentCard({ item }: { item: EvaluationItem }) {
  const a: ItemScore | null = item.automated;
  const judge = latestJudge(item);
  const raw = judge?.assessment ?? {};
  const refs = Array.isArray(raw.evidence_refs) ? (raw.evidence_refs as string[]) : [];
  return (
    <section className="card" aria-labelledby="item-assessment">
      <h2 id="item-assessment" style={{ marginTop: 0 }}>
        Automated assessment
      </h2>
      {!a ? (
        <p>
          <span className="tag">Not graded yet</span>{" "}
          {item.status === "failed" || item.error_kind
            ? errorText(item.error_kind)
            : "The judge has not graded this answer yet."}
        </p>
      ) : (
        <>
          <p>
            Automated outcome:{" "}
            <span className={`tag${a.outcome === "fail" ? " warn" : ""}`}>
              {outcomeText(a.outcome)}
            </span>
          </p>
          <p>
            Score: <strong>{scoreText(a.score, a.display_score)}</strong> out of 100
            {a.reasons.length > 0 && (
              <>
                {". "}
                {a.outcome === "pass" ? "Notes" : "Reason"}: {a.reasons.join("; ")}.
              </>
            )}
          </p>
          <p className="hint">
            Scores are rounded to one decimal for display only. The pass line of {PASS_LINE} is
            applied to the exact score first.
          </p>
          {a.critical_flags.length > 0 && (
            <Notice kind="err" role="status">
              Critical failure: {a.critical_flags.join("; ")}. This fails the item at any score.
            </Notice>
          )}
          <h3>Criteria</h3>
          <ul className="plain dims" aria-label="Scoring criteria">
            {a.dimensions.map((d) => (
              <li key={d.name}>
                <strong>{humanize(d.name)}</strong>:{" "}
                {d.excluded || d.score === null
                  ? `not counted${d.reason ? ` (${d.reason})` : ""}`
                  : `${d.score} of 100`}
                . Weight {d.original_weight}%
                {d.adjusted_weight !== null
                  ? `, ${num(d.adjusted_weight * 100, 1)}% after adjustment`
                  : ", not used"}
                .{d.justification ? ` ${d.justification}` : ""}
              </li>
            ))}
          </ul>
          {judge && <ModelLine a={judge} who="Judge model" />}
          {(raw.ambiguous === true ||
            raw.missing_required_evidence === true ||
            asText(raw.refusal_finding)) && (
            <ul className="plain" aria-label="Judge flags">
              {raw.ambiguous === true && <li>The judge flagged the case as ambiguous.</li>}
              {raw.missing_required_evidence === true && (
                <li>The judge found required evidence missing.</li>
              )}
              {asText(raw.refusal_finding) && (
                <li>Refusal finding: {asText(raw.refusal_finding)}.</li>
              )}
            </ul>
          )}
          {refs.length > 0 && (
            <p className="hint">
              Passages the judge relied on: {refs.join(", ")} ({countText(refs.length, "passage")}).
            </p>
          )}
        </>
      )}
    </section>
  );
}
