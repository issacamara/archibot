import type { ItemSummary, Report, Run, Tally } from "../../api/client";
import { itemPath } from "../../layout/router";
import { PASS_LINE, countText, errorText, humanize, rateText, round1, scoreText } from "./evalText";
import { NavLink } from "./parts";

const NO_ANSWER = "No answer saved";
const modelLabel = (k: string) => (k === "unknown" ? NO_ANSWER : k);

/** Average score, with the exact value only where rounding would lift it onto the pass line. */
const averageText = (t: Tally) =>
  t.average_score === null ? "Not available" : scoreText(t.average_score);

function Stats({ t }: { t: Tally }) {
  const decided = t.passes + t.fails;
  return (
    <dl className="stats">
      <div>
        <dt>Pass rate</dt>
        <dd>
          {rateText(t.pass_rate)}
          {t.pass_rate === null
            ? " (no question has a pass or fail yet)"
            : ` (${t.passes} of ${decided})`}
        </dd>
      </div>
      <div>
        <dt>Coverage</dt>
        <dd>
          {rateText(t.coverage)}
          {t.coverage === null ? "" : ` (${decided} of ${t.selected} decided)`}
        </dd>
      </div>
      <div>
        <dt>Average score</dt>
        <dd>
          {averageText(t)}
          {t.average_score === null ? "" : ` over ${countText(t.scored, "scored question")}`}
        </dd>
      </div>
      <div>
        <dt>Passes</dt>
        <dd>{t.passes}</dd>
      </div>
      <div>
        <dt>Fails</dt>
        <dd>{t.fails}</dd>
      </div>
      <div>
        <dt>Pending</dt>
        <dd>{t.pending}</dd>
      </div>
    </dl>
  );
}

function Breakdown({
  id,
  title,
  groups,
  label,
}: {
  id: string;
  title: string;
  groups: Record<string, Tally>;
  label: (k: string) => string;
}) {
  const keys = Object.keys(groups).sort();
  return (
    <section aria-labelledby={id}>
      <h3 id={id}>{title}</h3>
      {keys.length === 0 ? (
        <p className="hint">Nothing to show yet.</p>
      ) : (
        <ul className="plain groups" aria-label={title}>
          {keys.map((k) => (
            <li key={k}>
              <h4>
                {label(k)} <span className="hint">{countText(groups[k].selected, "question")}</span>
              </h4>
              <Stats t={groups[k]} />
            </li>
          ))}
        </ul>
      )}
    </section>
  );
}

/**
 * The single-run report (BR-021; UX-025): pass rate with its denominator, coverage, average
 * score, breakdowns, fallbacks, critical failures, judge and owner agreement, and execution
 * errors kept apart from grades. Rates the server could not compute read "Not available".
 */
export function ReportView({
  report,
  run,
  items,
}: {
  report: Report;
  run: Run;
  items: ItemSummary[];
}) {
  const o = report.overall;
  const types = Object.entries(report.response_types ?? {}).sort();
  const errors = Object.entries(report.errors ?? {}).sort();
  const usage = report.usage;
  const tokens = usage?.tokens ? Object.entries(usage.tokens).sort() : [];
  const agreed =
    report.agreement_rate === null
      ? null
      : Math.round(report.agreement_rate * report.agreement_compared);
  const link = (id: string) => (
    <NavLink to={itemPath(run.id, id)} label={`Review ${id}`}>
      {id}
    </NavLink>
  );
  // Rows that show a rounded score beside a fail: say plainly why it failed.
  const roundedFails = items.filter(
    (i) =>
      i.automated === "fail" &&
      i.score !== null &&
      i.score < PASS_LINE &&
      round1(i.score) >= PASS_LINE,
  );

  return (
    <section className="card" aria-labelledby="report-h">
      <h2 id="report-h" style={{ marginTop: 0 }}>
        Report
      </h2>
      <p className="hint">
        Pass rate is passes divided by passes plus fails. Coverage is passes plus fails divided by
        the questions selected, so pending, failed and unprocessed questions lower it. Scores are
        rounded to one decimal for display only; the pass line of {PASS_LINE} is applied to the
        exact score first.
      </p>
      <p className="hint">
        Answer model {run.configuration.answer_model}. Judge model {run.configuration.judge_model}.
        Question bank {run.bank_version}. Book index {run.index_version}.
      </p>

      <h3>Overall</h3>
      <Stats t={o} />
      <p>
        Judge and your verdicts agree on{" "}
        {agreed === null ? (
          <strong>Not available</strong>
        ) : (
          <strong>
            {rateText(report.agreement_rate)} ({agreed} of {report.agreement_compared})
          </strong>
        )}{" "}
        {agreed === null
          ? "(no question has both an automated pass or fail and your verdict)."
          : "of the questions that have both an automated pass or fail and your verdict."}
      </p>

      {roundedFails.length > 0 && (
        <p className="notice" role="note">
          <span>
            {roundedFails.map((i) => i.question_id).join(", ")}{" "}
            {roundedFails.length === 1 ? "shows" : "show"} a score that rounds to {PASS_LINE}.0 but
            failed: the exact score is below {PASS_LINE}.
          </span>
        </p>
      )}

      <Breakdown id="report-cat" title="By category" groups={report.by_category} label={humanize} />
      <Breakdown
        id="report-model"
        title="By answer model"
        groups={report.by_model}
        label={modelLabel}
      />

      <h3>Response types</h3>
      {types.length === 0 ? (
        <p className="hint">No answers saved yet.</p>
      ) : (
        <>
          <ul className="plain" aria-label="Response types">
            {types.map(([k, n]) => (
              <li key={k}>
                {humanize(k)}: {n}
              </li>
            ))}
          </ul>
          <p className="hint">A refusal or clarification is a response type, not a grade.</p>
        </>
      )}

      <h3>Model fallbacks</h3>
      {report.fallback_events.length === 0 ? (
        <p className="hint">No fallback was used.</p>
      ) : (
        <ul className="plain" aria-label="Fallback events">
          {report.fallback_events.map((f, n) => (
            <li key={`${f.item_id}-${n}`}>
              {link(f.item_id)}: {f.reason}. Answered by {f.model ?? "no model"}.
            </li>
          ))}
        </ul>
      )}

      <h3>Critical failures</h3>
      {report.critical_failures.length === 0 ? (
        <p className="hint">No critical failure.</p>
      ) : (
        <ul className="plain" aria-label="Critical failures">
          {report.critical_failures.map((c) => (
            <li key={c.item_id}>
              {link(c.item_id)}: {c.flags.join("; ")}
            </li>
          ))}
        </ul>
      )}

      <h3>Stopped on an error</h3>
      {errors.length === 0 ? (
        <p className="hint">No question stopped on an error.</p>
      ) : (
        <>
          <ul className="plain" aria-label="Execution errors">
            {errors.map(([k, n]) => (
              <li key={k}>
                {countText(n, "question")}: {errorText(k)}
              </li>
            ))}
          </ul>
          <p className="hint">Errors are not grades; these questions stay pending.</p>
        </>
      )}

      {usage && typeof usage.cost === "number" && (
        <>
          <h3>Usage</h3>
          <p>
            {countText(usage.attempts, "model attempt")}
            {tokens.length > 0 && `; ${tokens.map(([k, v]) => `${k} ${v}`).join(", ")}`}. Known cost
            ${usage.cost.toFixed(4)}
            {usage.cost_unknown_attempts > 0
              ? `, not counting ${countText(usage.cost_unknown_attempts, "attempt")} with unknown cost`
              : ""}
            .
          </p>
        </>
      )}
    </section>
  );
}
