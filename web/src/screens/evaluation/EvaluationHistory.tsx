import { useCallback, useEffect, useRef, useState } from "react";
import { ApiError, deleteRun, listRuns, type Run } from "../../api/client";
import { IconList } from "../../layout/icons";
import { navigate } from "../../layout/router";
import { useToast } from "../../layout/Toasts";
import {
  STATE_LABEL,
  countText,
  isTerminal,
  localText,
  problemFrom,
  type Problem,
} from "./evalText";
import { ConfirmDialog, NavLink, Notice, ProblemNotice } from "./parts";

type Load =
  | { kind: "loading" }
  | { kind: "error"; problem: Problem }
  | { kind: "ready"; runs: Run[]; next: string | null };

/** Run history (UX-023, UX-024): newest first, progress for every run, confirmed delete. */
export function EvaluationHistory() {
  const toast = useToast();
  const [load, setLoad] = useState<Load>({ kind: "loading" });
  const [attempt, setAttempt] = useState(0);
  const [more, setMore] = useState<"idle" | "busy" | Problem>("idle");
  const [del, setDel] = useState<{ run: Run; trigger: HTMLElement } | null>(null);
  const [delBusy, setDelBusy] = useState(false);
  const [delFailed, setDelFailed] = useState<Problem | null>(null);
  const h1 = useRef<HTMLHeadingElement>(null);
  const focusH1 = useRef(false);

  useEffect(() => {
    let live = true;
    listRuns().then(
      (page) => live && setLoad({ kind: "ready", runs: page.runs, next: page.next_cursor }),
      (e) => live && setLoad({ kind: "error", problem: problemFrom(e, "Loading runs") }),
    );
    return () => {
      live = false;
    };
  }, [attempt]);

  // Focus the heading only after the modal dialog is gone (a modal makes the page inert).
  useEffect(() => {
    if (focusH1.current && !del) {
      focusH1.current = false;
      h1.current?.focus();
    }
  });

  const loadMore = useCallback(async () => {
    if (load.kind !== "ready" || !load.next) return;
    setMore("busy");
    try {
      const page = await listRuns(load.next);
      setLoad((l) =>
        l.kind === "ready"
          ? { kind: "ready", runs: [...l.runs, ...page.runs], next: page.next_cursor }
          : l,
      );
      setMore("idle");
    } catch (e) {
      setMore(problemFrom(e, "Loading more runs"));
    }
  }, [load]);

  function closeDialog() {
    const trigger = del?.trigger;
    setDel(null);
    setDelFailed(null);
    if (trigger?.isConnected) trigger.focus();
  }

  async function confirmDelete() {
    if (!del) return;
    setDelBusy(true);
    setDelFailed(null);
    const id = del.run.id;
    try {
      try {
        await deleteRun(id);
      } catch (e) {
        if (!(e instanceof ApiError && e.status === 404)) throw e; // already gone: same outcome
      }
      focusH1.current = true;
      setDel(null);
      setLoad((l) => (l.kind === "ready" ? { ...l, runs: l.runs.filter((r) => r.id !== id) } : l));
      toast("Run deleted.");
    } catch (e) {
      setDelFailed(problemFrom(e, "Deleting the run"));
    } finally {
      setDelBusy(false);
    }
  }

  let body;
  if (load.kind === "loading") {
    body = (
      <div className="card" role="status">
        <p className="load-label">Loading runs...</p>
      </div>
    );
  } else if (load.kind === "error") {
    body = (
      <ProblemNotice problem={load.problem}>
        <div className="row">
          <button
            type="button"
            className="primary"
            onClick={() => {
              setLoad({ kind: "loading" });
              setAttempt(attempt + 1);
            }}
          >
            Retry
          </button>
        </div>
      </ProblemNotice>
    );
  } else if (!load.runs.length) {
    body = (
      <div className="card empty">
        <div className="art">
          <IconList />
        </div>
        <h2 style={{ marginTop: 0 }}>No evaluation runs yet</h2>
        <p className="lead">
          Pick some of the 70 bank questions and start a run. It keeps going if you close the
          browser, and it appears here.
        </p>
        <NavLink to="/evaluations/new" primary>
          New run
        </NavLink>
      </div>
    );
  } else {
    const active = load.runs.find((r) => !isTerminal(r.state));
    body = (
      <>
        {active && (
          <Notice role="status">
            A run is in progress ({STATE_LABEL[active.state]}). Only one run can be active, so a new
            run can start when it finishes or is cancelled.
          </Notice>
        )}
        <ul className="runs" aria-label="Evaluation runs">
          {load.runs.map((r) => (
            <RunRow key={r.id} run={r} onDelete={(run, trigger) => setDel({ run, trigger })} />
          ))}
        </ul>
        {more !== "idle" && more !== "busy" && <ProblemNotice problem={more} />}
        {load.next && (
          <div className="row">
            <button
              type="button"
              aria-disabled={more === "busy"}
              onClick={() => more !== "busy" && void loadMore()}
            >
              {more === "busy" ? "Loading..." : "Show older runs"}
            </button>
          </div>
        )}
      </>
    );
  }

  return (
    <>
      <h1 tabIndex={-1} ref={h1}>
        Evaluations
      </h1>
      <p className="lead">
        Runs ask the bank questions with your chosen models and grade the answers. Progress is kept
        until you delete a run.
      </p>
      {load.kind === "ready" && load.runs.length > 0 && (
        <div className="row" style={{ marginTop: 0, marginBottom: "1rem" }}>
          <NavLink to="/evaluations/new" primary>
            New run
          </NavLink>
        </div>
      )}
      {body}
      {del && (
        <ConfirmDialog
          title="Delete this run permanently?"
          confirmLabel="Delete run"
          busy={delBusy}
          failed={delFailed}
          onConfirm={() => void confirmDelete()}
          onClose={closeDialog}
        >
          <p>
            The run started {localText(del.run.created_at)} with{" "}
            {countText(del.run.question_ids.length, "question")} and its answers, grades and notes
            will be removed. This cannot be undone.
          </p>
        </ConfirmDialog>
      )}
    </>
  );
}

function RunRow({ run, onDelete }: { run: Run; onDelete: (r: Run, trigger: HTMLElement) => void }) {
  const total = run.question_ids.length;
  const name = `run started ${localText(run.created_at)}`;
  const done = run.completed;
  return (
    <li className="card run">
      <h2 style={{ marginTop: 0 }}>
        <a
          href={`/evaluations/${run.id}`}
          onClick={(e) => {
            e.preventDefault();
            navigate(`/evaluations/${run.id}`);
          }}
        >
          Started {localText(run.created_at)}
        </a>
      </h2>
      <p className="entry-meta">
        <span className="tag">{STATE_LABEL[run.state]}</span> {done} of {total} complete
        {run.pending > 0 ? `, ${run.pending} pending` : ""}
      </p>
      <progress value={done} max={total} aria-label={`Progress of ${name}`} />
      <p className="hint">
        Answer: {run.configuration.answer_model}. Judge: {run.configuration.judge_model}. Bank{" "}
        {run.bank_version}.
      </p>
      <div className="row">
        <NavLink
          to={`/evaluations/${run.id}`}
          label={`${isTerminal(run.state) ? "Open" : "Watch progress of"} ${name}`}
        >
          {isTerminal(run.state) ? "Open" : "Watch progress"}
        </NavLink>
        {isTerminal(run.state) ? (
          <button
            type="button"
            className="small danger"
            aria-label={`Delete ${name}`}
            onClick={(e) => onDelete(run, e.currentTarget)}
          >
            Delete
          </button>
        ) : (
          <span className="hint">Finish or cancel the run before deleting it.</span>
        )}
      </div>
    </li>
  );
}
