import { useCallback, useEffect, useRef, useState } from "react";
import {
  ApiError,
  getRun,
  runAction,
  type EvaluationAction,
  type ItemSummary,
  type RunDetail,
} from "../../api/client";
import { itemPath } from "../../layout/router";
import {
  STATE_LABEL,
  countText,
  errorText,
  failReason,
  humanize,
  isTerminal,
  itemStatus,
  localText,
  outcomeText,
  problemFrom,
  retryable,
  reviewable,
  scoreText,
  utcText,
  type Problem,
} from "./evalText";
import { ConfirmDialog, NavLink, Notice, ProblemNotice } from "./parts";
import { ReportView } from "./ReportView";

/** Live progress is polled; a stalled connection keeps the last view and keeps trying. */
export const POLL_MS = 3000;

type Action = EvaluationAction["action"];
const DONE_WORD: Record<Action, string> = {
  pause: "Pause requested.",
  resume: "Resumed.",
  cancel: "Run cancelled.",
  retry: "Retry queued.",
};

/** Run progress (BR-019, BR-022; UX-023, UX-026): live state, controls, quota wait, parked items. */
export function EvaluationProgress({ runId }: { runId: string }) {
  const [detail, setDetail] = useState<RunDetail | null>(null);
  const [gone, setGone] = useState<Problem | null>(null);
  const [offline, setOffline] = useState(false);
  const [busy, setBusy] = useState<Action | null>(null);
  const [problem, setProblem] = useState<Problem | null>(null);
  const [notice, setNotice] = useState("");
  const [cancelling, setCancelling] = useState<HTMLElement | null>(null);
  const keys = useRef(new Map<string, string>());
  const h1 = useRef<HTMLHeadingElement>(null);
  const alive = useRef(true);

  // Sequence guard: a slow older poll must not overwrite a newer response.
  const issued = useRef(0);
  const applied = useRef(0);
  const fetchRun = useCallback(async () => {
    const mine = ++issued.current;
    try {
      const d = await getRun(runId);
      if (!alive.current || mine < applied.current) return;
      applied.current = mine;
      setDetail(d);
      setOffline(false);
      setGone(null);
    } catch (e) {
      if (!alive.current || mine < applied.current) return;
      applied.current = mine;
      if (e instanceof ApiError && (e.status === 404 || e.status === 403))
        setGone(problemFrom(e, "Loading the run"));
      else setOffline(true); // keep what we have and try again on the next tick
    }
  }, [runId]);

  useEffect(() => {
    alive.current = true;
    void fetchRun();
    return () => {
      alive.current = false;
    };
  }, [fetchRun]);

  const state = detail?.run.state;
  const stop = !!gone || (state !== undefined && isTerminal(state));
  useEffect(() => {
    if (stop) return;
    const tick = () => document.visibilityState !== "hidden" && void fetchRun();
    const timer = setInterval(tick, POLL_MS);
    // Coming back to the tab or the network refreshes at once, so a reopened run is current.
    window.addEventListener("online", tick);
    document.addEventListener("visibilitychange", tick);
    return () => {
      clearInterval(timer);
      window.removeEventListener("online", tick);
      document.removeEventListener("visibilitychange", tick);
    };
  }, [stop, fetchRun]);

  async function act(action: Action, item_ids?: string[]) {
    if (!detail) return;
    const sig = `${action}:${(item_ids ?? []).join(",")}`;
    // The server records the key only after an action succeeds. A key is kept only after an
    // outcome the owner could not see (network error, 5xx, 408, 425), so the same action retried
    // right away is applied at most once. Any other attempt clears every kept key first: a later
    // different action, or the same one after something else succeeded, must never replay an
    // old key. A success and a definitive 4xx refusal (nothing applied) leave no key behind.
    for (const k of [...keys.current.keys()]) if (k !== sig) keys.current.delete(k);
    if (!keys.current.has(sig)) keys.current.set(sig, crypto.randomUUID());
    setBusy(action);
    setProblem(null);
    try {
      const run = await runAction(
        runId,
        item_ids ? { action, item_ids } : { action },
        keys.current.get(sig)!,
      );
      keys.current.clear();
      setDetail({ ...detail, run });
      setNotice(DONE_WORD[action]);
      setCancelling(null);
      void fetchRun();
    } catch (e) {
      const unknown = e instanceof ApiError && (e.status === 408 || e.status === 425);
      if (e instanceof ApiError && e.status >= 400 && e.status < 500 && !unknown)
        keys.current.delete(sig);
      setProblem(problemFrom(e, `${action[0].toUpperCase()}${action.slice(1)}`));
      setCancelling(null);
      if (e instanceof ApiError && (e.status === 409 || e.status === 404)) void fetchRun();
    } finally {
      setBusy(null);
    }
  }

  if (gone)
    return (
      <>
        <h1 tabIndex={-1} ref={h1}>
          Evaluation run
        </h1>
        <ProblemNotice problem={gone}>
          <div className="row">
            <NavLink to="/evaluations">Back to runs</NavLink>
          </div>
        </ProblemNotice>
      </>
    );
  if (!detail)
    return (
      <>
        <h1 tabIndex={-1} ref={h1}>
          Evaluation run
        </h1>
        {offline ? (
          <ProblemNotice problem={{ title: "Could not load the run.", detail: "Trying again." }}>
            <div className="row">
              <button type="button" className="primary" onClick={() => void fetchRun()}>
                Retry now
              </button>
            </div>
          </ProblemNotice>
        ) : (
          <p className="load-label" role="status">
            Loading run...
          </p>
        )}
      </>
    );

  const { run, items } = detail;
  const total = run.question_ids.length;
  const live = !isTerminal(run.state);
  const waiting = run.state === "waiting_for_quota_reset";
  const parked = items.filter((i) => i.status === "pending" && i.error_kind);
  const failed = items.filter((i) => i.status === "failed");
  const unprocessed = items.filter((i) => i.status === "unprocessed");
  const canRetry = run.state === "completed_with_errors";
  const retryIds = items.filter(retryable).map((i) => i.question_id);
  const busyOn = busy !== null;
  const button = (action: Action, text: string, danger = false, primary = false) => (
    <button
      type="button"
      className={danger ? "danger" : primary ? "primary" : undefined}
      aria-disabled={busyOn}
      onClick={(e) => {
        if (busyOn) return;
        if (action === "cancel") setCancelling(e.currentTarget);
        else void act(action);
      }}
    >
      {busy === action ? "Working..." : text}
    </button>
  );

  return (
    <>
      <h1 tabIndex={-1} ref={h1}>
        Evaluation run
      </h1>
      <p className="lead">Started {localText(run.created_at)}</p>
      <div className="sr" role="status" aria-live="polite">
        {`Run ${STATE_LABEL[run.state]}. ${run.completed} of ${total} complete.`}
        {notice ? ` ${notice}` : ""}
      </div>

      <section className="card" aria-labelledby="run-state">
        <h2 id="run-state" style={{ marginTop: 0 }}>
          Status: {STATE_LABEL[run.state]}
        </h2>
        <progress value={run.completed} max={total} aria-label="Items complete" />
        <p>
          {run.completed} of {countText(total, "question")} complete
          {run.pending > 0 ? `, ${run.pending} pending` : ""}
          {live ? "." : ". The run has ended."}
        </p>
        <p className="hint">
          Answer model {run.configuration.answer_model}. Judge model {run.configuration.judge_model}
          .
        </p>

        {run.state === "queued" && <p>Waiting for the worker to pick up the first question.</p>}
        {run.state === "paused" && (
          <Notice role="status">
            Paused. Nothing runs until you resume. The question being processed finished and was
            saved.
          </Notice>
        )}
        {waiting && (
          <Notice role="status">
            Waiting for the shared daily model allowance to reset.{" "}
            {run.resume_at
              ? `The run resumes by itself at ${utcText(run.resume_at)} (your time: ${localText(run.resume_at)}).`
              : "It resumes by itself after the next 00:00 UTC reset."}{" "}
            No action is needed, and paid models are never used to skip the wait.
          </Notice>
        )}
        {run.state === "cancelled" && (
          <Notice role="status">
            Cancelled. Results already saved are kept.
            {unprocessed.length > 0 &&
              ` ${countText(unprocessed.length, "question")} ${unprocessed.length === 1 ? "was" : "were"} not processed.`}
          </Notice>
        )}
        {run.state === "completed" && (
          <Notice kind="ok" role="status">
            Completed. Every question was answered and graded.
          </Notice>
        )}
        {canRetry && (
          <Notice role="status">
            Completed with errors. {countText(parked.length + failed.length, "question")} stopped on
            an error and can be retried; finished questions are not repeated.
          </Notice>
        )}
        {run.error_code && <p className="hint">Run error code: {run.error_code}</p>}

        {problem && <ProblemNotice problem={problem} />}
        {offline && (
          <Notice role="status">
            Connection lost. Showing the last known progress and retrying. The run keeps going on
            the server.
          </Notice>
        )}

        <div className="row">
          {(run.state === "queued" || run.state === "running" || waiting) &&
            button("pause", "Pause")}
          {run.state === "paused" && button("resume", "Resume", false, true)}
          {canRetry &&
            retryIds.length > 0 &&
            button("retry", "Retry failed questions", false, true)}
          {live && button("cancel", "Cancel run", true)}
          <NavLink to="/evaluations">All runs</NavLink>
        </div>
      </section>

      <ReportView report={detail.report} run={run} items={items} />

      <section className="card" aria-labelledby="run-items">
        <h2 id="run-items" style={{ marginTop: 0 }}>
          Questions
        </h2>
        <ul className="items" aria-label="Questions in this run">
          {items.map((i) => (
            <ItemRow
              key={i.question_id}
              runId={run.id}
              item={i}
              onRetry={canRetry && retryable(i) ? () => void act("retry", [i.question_id]) : null}
              busy={busyOn}
            />
          ))}
        </ul>
      </section>

      {cancelling && (
        <ConfirmDialog
          title="Cancel this run?"
          confirmLabel="Cancel run"
          cancelLabel="Keep running"
          busy={busy === "cancel"}
          failed={null}
          onConfirm={() => void act("cancel")}
          onClose={() => {
            const t = cancelling;
            setCancelling(null);
            if (t.isConnected) t.focus();
          }}
        >
          <p>
            No new questions will start and a cancelled run cannot be restarted. The answer being
            processed is kept, and results already saved stay. Unprocessed questions stay listed.
          </p>
        </ConfirmDialog>
      )}
    </>
  );
}

function ItemRow({
  runId,
  item,
  onRetry,
  busy,
}: {
  runId: string;
  item: ItemSummary;
  onRetry: (() => void) | null;
  busy: boolean;
}) {
  const reason = errorText(item.error_kind);
  const why = failReason(item);
  return (
    <li className="item">
      <div className="item-head">
        <strong>{item.question_id}</strong> <span className="tag">{itemStatus(item)}</span>
        <span className="hint"> {item.category}</span>
      </div>
      {reason && <p className="hint">{reason}</p>}
      {item.status === "complete" && (
        <p className="hint">
          {item.response_type ? `Response: ${humanize(item.response_type)}. ` : ""}
          {item.actual_model ? `Answered by ${item.actual_model}. ` : ""}
          {item.final_verdict
            ? `Verdict: ${item.final_verdict}.`
            : item.automated
              ? `Automated: ${item.automated.replace("_", " ")}.`
              : ""}
        </p>
      )}
      {item.automated && (
        <p className="hint">
          Automated outcome: {outcomeText(item.automated)}.
          {item.score !== null ? ` Score ${scoreText(item.score)}.` : ""}
          {why ? ` ${why}` : ""}
          {item.owner_verdict ? ` Your verdict: ${outcomeText(item.owner_verdict)}.` : ""}
        </p>
      )}
      <div className="row">
        {reviewable(item) && (
          <NavLink to={itemPath(runId, item.question_id)} label={`Review ${item.question_id}`}>
            Review
          </NavLink>
        )}
        {onRetry && (
          <button
            type="button"
            className="small"
            aria-label={`Retry ${item.question_id}`}
            aria-disabled={busy}
            onClick={() => !busy && onRetry()}
          >
            Retry
          </button>
        )}
      </div>
    </li>
  );
}
