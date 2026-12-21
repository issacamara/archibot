import { useCallback, useEffect, useRef, useState } from "react";
import { ApiError, getItem, getRun, type EvaluationItem, type ItemSummary } from "../../api/client";
import { itemPath } from "../../layout/router";
import { itemStatus, problemFrom, retryable, reviewable, type Problem } from "./evalText";
import { AssessmentCard, EvidenceCards } from "./ItemDetail";
import { NavLink, Notice, ProblemNotice } from "./parts";
import { ReviewForm } from "./ReviewForm";

/** A question that has not finished refreshes itself this often (not while the tab is hidden). */
export const ITEM_POLL_MS = 3000;

/**
 * Single-question review (BR-018, BR-021; UX-022, UX-025, UX-027): the answer with its
 * citations and retrieved passages, the judge's assessment kept apart from the owner's verdict,
 * and an autosaving review. The machine parts refresh by polling while the question is still
 * being processed; the owner's edits are never replaced by a refresh.
 */
export function EvaluationReview({ runId, itemId }: { runId: string; itemId: string }) {
  const [item, setItem] = useState<EvaluationItem | null>(null);
  const [gone, setGone] = useState<Problem | null>(null);
  const [offline, setOffline] = useState(false);
  const [order, setOrder] = useState<ItemSummary[]>([]);
  const alive = useRef(true);
  const issued = useRef(0);
  const applied = useRef(0);

  // Sequence guard: a slow older response must not overwrite a newer one.
  const fetchItem = useCallback(async () => {
    const mine = ++issued.current;
    try {
      const next = await getItem(runId, itemId);
      if (!alive.current || mine < applied.current) return;
      applied.current = mine;
      setItem(next);
      setOffline(false);
      setGone(null);
    } catch (e) {
      if (!alive.current || mine < applied.current) return;
      applied.current = mine;
      if (e instanceof ApiError && (e.status === 404 || e.status === 403))
        setGone(problemFrom(e, "Loading the question"));
      else setOffline(true);
    }
  }, [runId, itemId]);

  useEffect(() => {
    alive.current = true;
    void Promise.resolve().then(fetchItem); // loads after mount, never during the effect
    return () => {
      alive.current = false;
    };
  }, [fetchItem]);

  useEffect(() => {
    // The run's question order, for Previous and Next. Failing to load it only hides them.
    let live = true;
    getRun(runId)
      .then((d) => live && setOrder(d.items))
      .catch(() => undefined);
    return () => {
      live = false;
    };
  }, [runId]);

  const waiting = !!item && item.status === "pending" && !item.error_kind;
  const stop = !!gone || !waiting;
  useEffect(() => {
    if (stop) return;
    const tick = () => document.visibilityState !== "hidden" && void fetchItem();
    const timer = setInterval(tick, ITEM_POLL_MS);
    window.addEventListener("online", tick);
    document.addEventListener("visibilitychange", tick);
    return () => {
      clearInterval(timer);
      window.removeEventListener("online", tick);
      document.removeEventListener("visibilitychange", tick);
    };
  }, [stop, fetchItem]);

  // A save that re-reads the item hands the newer copy up; any older poll is then ignored.
  const adopt = useCallback((next: EvaluationItem) => {
    applied.current = ++issued.current;
    setItem(next);
  }, []);

  const back = <NavLink to={`/evaluations/${encodeURIComponent(runId)}`}>Back to the run</NavLink>;

  if (gone)
    return (
      <>
        <h1 tabIndex={-1}>Review {itemId}</h1>
        <ProblemNotice
          problem={
            gone.title.startsWith("That run")
              ? { title: "That question or run no longer exists.", detail: gone.detail }
              : gone
          }
        >
          <div className="row">
            <NavLink to="/evaluations">Back to runs</NavLink>
          </div>
        </ProblemNotice>
      </>
    );
  if (!item)
    return (
      <>
        <h1 tabIndex={-1}>Review {itemId}</h1>
        {offline ? (
          <ProblemNotice
            problem={{ title: "Could not load the question.", detail: "Trying again." }}
          >
            <div className="row">
              <button type="button" className="primary" onClick={() => void fetchItem()}>
                Retry now
              </button>
              {back}
            </div>
          </ProblemNotice>
        ) : (
          <p className="load-label" role="status">
            Loading question...
          </p>
        )}
      </>
    );

  const list = order.filter(reviewable);
  const at = list.findIndex((i) => i.question_id === itemId);
  const prev = at > 0 ? list[at - 1] : null;
  const next = at >= 0 && at < list.length - 1 ? list[at + 1] : null;
  // The item itself is the freshest source for its state; the run's list only gives the order.
  const status = itemStatus(item);
  const canRetry = retryable({ status: item.status, error_kind: item.error_kind });

  return (
    <>
      <h1 tabIndex={-1}>Review {item.question_id}</h1>
      <p className="lead">
        <span className="tag">{status}</span> {item.question.category}
      </p>
      <div className="row" style={{ marginTop: 0, marginBottom: "1rem" }}>
        {back}
        {prev && (
          <NavLink
            to={itemPath(runId, prev.question_id)}
            label={`Previous question ${prev.question_id}`}
          >
            Previous
          </NavLink>
        )}
        {next && (
          <NavLink
            to={itemPath(runId, next.question_id)}
            label={`Next question ${next.question_id}`}
          >
            Next
          </NavLink>
        )}
      </div>

      {offline && (
        <Notice role="status">
          Connection lost. Showing the last known question and retrying. Your review edits are kept.
        </Notice>
      )}
      {waiting && (
        <Notice role="status">
          This question has not finished yet, so there may be nothing to grade. This page updates by
          itself. You can already write a note.
        </Notice>
      )}
      {item.status === "unprocessed" && (
        <Notice role="status">
          Not processed. The run was cancelled before this question ran.
        </Notice>
      )}
      {canRetry && (
        <Notice role="status">
          This question stopped on an error and is pending, not graded. Retry it from the run page;
          other questions keep their results.
        </Notice>
      )}

      <EvidenceCards item={item} />
      <AssessmentCard item={item} />
      <ReviewForm key={`${runId}/${itemId}`} runId={runId} item={item} onItem={adopt} />
    </>
  );
}
