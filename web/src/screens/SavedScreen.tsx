import { useEffect, useRef, useState } from "react";
import { ApiError, deleteEntry, listEntries, updateEntry, type Entry } from "../api/client";
import { IconBook, IconBookmark } from "../layout/icons";
import { navigate } from "../layout/router";
import { useToast } from "../layout/Toasts";
import { formatCitation } from "./AnswerPanel";

type Load = { kind: "loading" } | { kind: "error" } | { kind: "ready"; entries: Entry[] };

// Real instants, not strings (offsets and fractions differ); invalid dates last. Array.sort is stable.
const time = (e: Entry) => Date.parse(e.created_at) || -Infinity;
export const newestFirst = (a: Entry, b: Entry) => {
  const x = time(a);
  const y = time(b);
  return x === y ? 0 : y > x ? 1 : -1;
};
const plural = (n: number) => `${n} ${n === 1 ? "entry" : "entries"}`;

function EntryCard({
  entry,
  onSaved,
  onGone,
  onDelete,
}: {
  entry: Entry;
  onSaved: (e: Entry) => void;
  onGone: (id: string) => void;
  onDelete: (e: Entry, trigger: HTMLElement) => void;
}) {
  const toast = useToast();
  const [editing, setEditing] = useState(false);
  const [q, setQ] = useState(entry.question);
  const [a, setA] = useState(entry.answer);
  const [err, setErr] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const qRef = useRef<HTMLTextAreaElement>(null);
  const aRef = useRef<HTMLTextAreaElement>(null);
  const editBtn = useRef<HTMLButtonElement>(null);
  const wasEditing = useRef(false);

  // Focus moves into the form on Edit and back to the Edit button on Save or Cancel.
  useEffect(() => {
    if (editing) qRef.current?.focus();
    else if (wasEditing.current) editBtn.current?.focus();
    wasEditing.current = editing;
  }, [editing]);

  const citation = (
    <div className="cite">
      <IconBook />
      <div>
        <b>{editing ? "Citation (read-only)" : "Citation"}</b>
        {entry.citation.map((c) => (
          <div key={c.chunk_ids.join()}>{formatCitation(c)}</div>
        ))}
      </div>
    </div>
  );

  function start() {
    setQ(entry.question);
    setA(entry.answer);
    setErr(null);
    setEditing(true);
  }

  async function save() {
    const question = q.trim();
    const answer = a.trim();
    if (!question || !answer) {
      setErr("Question and answer cannot be empty");
      (question ? aRef : qRef).current?.focus();
      return;
    }
    setBusy(true);
    try {
      onSaved(await updateEntry(entry.id, { question, answer }));
      setEditing(false);
      toast("Changes saved.");
    } catch (e) {
      if (e instanceof ApiError && e.status === 404) {
        onGone(entry.id);
        toast("This answer no longer exists.");
      } else setErr("Could not save changes. Try again.");
    } finally {
      setBusy(false);
    }
  }

  if (editing) {
    const id = `e${entry.id}`;
    const describedBy = err ? `${id}err` : undefined;
    return (
      <div className="card entry-edit">
        <label htmlFor={`${id}q`}>Question</label>
        <textarea
          id={`${id}q`}
          ref={qRef}
          value={q}
          maxLength={2000}
          aria-invalid={err && !q.trim() ? true : undefined}
          aria-describedby={describedBy}
          onChange={(e) => setQ(e.target.value)}
        />
        <label htmlFor={`${id}a`}>Answer</label>
        <textarea
          id={`${id}a`}
          ref={aRef}
          value={a}
          maxLength={20000}
          aria-invalid={err && !a.trim() ? true : undefined}
          aria-describedby={describedBy}
          onChange={(e) => setA(e.target.value)}
        />
        {citation}
        {err && (
          <p id={`${id}err`} className="field-err" role="alert">
            {err}
          </p>
        )}
        <div className="row">
          <button
            type="button"
            className="primary"
            aria-disabled={busy}
            onClick={() => !busy && save()}
          >
            Save changes
          </button>
          <button type="button" onClick={() => setEditing(false)}>
            Cancel
          </button>
        </div>
      </div>
    );
  }

  return (
    <article className="card entry">
      <p className="entry-meta">
        Saved{" "}
        <time dateTime={entry.created_at}>{new Date(entry.created_at).toLocaleDateString()}</time>
      </p>
      <h2>{entry.question}</h2>
      <div className="answer">
        <p>{entry.answer}</p>
      </div>
      {citation}
      <div className="row">
        <button type="button" className="small" ref={editBtn} onClick={start}>
          Edit<span className="sr"> entry: {entry.question}</span>
        </button>
        <button
          type="button"
          className="small danger"
          onClick={(e) => onDelete(entry, e.currentTarget)}
        >
          Delete<span className="sr"> entry: {entry.question}</span>
        </button>
      </div>
    </article>
  );
}

function DeleteDialog({
  busy,
  failed,
  onConfirm,
  onClose,
}: {
  busy: boolean;
  failed: boolean;
  onConfirm: () => void;
  onClose: () => void;
}) {
  const dlg = useRef<HTMLDialogElement>(null);
  const cancel = useRef<HTMLButtonElement>(null);
  useEffect(() => {
    dlg.current?.showModal();
    cancel.current?.focus(); // safe default: Cancel (UX-017)
  }, []);
  return (
    <dialog ref={dlg} aria-labelledby="dlg-t" onClose={onClose}>
      <h2 id="dlg-t" style={{ marginTop: 0 }}>
        Delete this entry permanently?
      </h2>
      <p>This cannot be undone.</p>
      {failed && (
        <p className="field-err" role="alert">
          Could not delete. Try again.
        </p>
      )}
      <div className="row">
        <button type="button" ref={cancel} onClick={() => dlg.current?.close()}>
          Cancel
        </button>
        <button
          type="button"
          className="danger"
          aria-disabled={busy}
          onClick={() => !busy && onConfirm()}
        >
          Delete
        </button>
      </div>
    </dialog>
  );
}

export function SavedScreen() {
  const toast = useToast();
  const [load, setLoad] = useState<Load>({ kind: "loading" });
  const [attempt, setAttempt] = useState(0);
  const [del, setDel] = useState<{ entry: Entry; trigger: HTMLElement } | null>(null);
  const [delBusy, setDelBusy] = useState(false);
  const [delFailed, setDelFailed] = useState(false);
  const h1 = useRef<HTMLHeadingElement>(null);

  useEffect(() => {
    let live = true;
    listEntries().then(
      (entries) => live && setLoad({ kind: "ready", entries: entries.sort(newestFirst) }),
      () => live && setLoad({ kind: "error" }),
    );
    return () => {
      live = false;
    };
  }, [attempt]);

  const entries = load.kind === "ready" ? load.entries : [];
  // Functional updates only: an in-flight response must never overwrite newer list state.
  const patch = (fn: (e: Entry[]) => Entry[]) =>
    setLoad((l) => (l.kind === "ready" ? { kind: "ready", entries: fn(l.entries) } : l));
  const focusH1 = useRef(false);

  // Heading focus happens after the modal dialog has unmounted (a modal makes the page inert).
  useEffect(() => {
    if (focusH1.current && !del) {
      focusH1.current = false;
      h1.current?.focus();
    }
  });

  // Cancel, Escape or backdrop close: back to the Delete button that opened the dialog.
  function closeDialog() {
    const trigger = del?.trigger;
    setDel(null);
    setDelFailed(false);
    if (trigger?.isConnected) trigger.focus();
  }

  async function confirmDelete() {
    if (!del) return;
    setDelBusy(true);
    setDelFailed(false);
    const id = del.entry.id;
    try {
      try {
        await deleteEntry(id);
      } catch (e) {
        if (!(e instanceof ApiError && e.status === 404)) throw e; // already gone: same outcome
      }
      const left = entries.filter((e) => e.id !== id).length;
      focusH1.current = true; // the trigger row is gone; focus once the dialog is unmounted
      setDel(null);
      patch((all) => all.filter((e) => e.id !== id));
      toast(`Entry deleted. ${plural(left)} remain in Saved answers.`);
    } catch {
      setDelFailed(true);
    } finally {
      setDelBusy(false);
    }
  }

  let body;
  if (load.kind === "loading") {
    body = (
      <div className="card" role="status">
        <p className="load-label">Loading saved answers...</p>
      </div>
    );
  } else if (load.kind === "error") {
    body = (
      <div className="notice err" role="alert">
        <div>
          <strong>Could not load saved answers.</strong>
          <div className="row" style={{ marginTop: ".6rem" }}>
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
        </div>
      </div>
    );
  } else if (!entries.length) {
    body = (
      <div className="card empty">
        <div className="art">
          <IconBookmark />
        </div>
        <h2 style={{ marginTop: 0 }}>No saved answers yet</h2>
        <p className="lead">Save an answer from the Ask screen and it will appear here.</p>
        <a
          className="btn primary"
          href="/"
          onClick={(e) => {
            e.preventDefault();
            navigate("/");
          }}
        >
          Go to Ask
        </a>
      </div>
    );
  } else {
    body = entries.map((e) => (
      <EntryCard
        key={e.id}
        entry={e}
        onSaved={(u) => patch((all) => all.map((x) => (x.id === u.id ? u : x)))}
        onGone={(id) => {
          focusH1.current = true;
          patch((all) => all.filter((x) => x.id !== id));
        }}
        onDelete={(entry, trigger) => {
          setDelFailed(false);
          setDel({ entry, trigger });
        }}
      />
    ));
  }

  return (
    <>
      <h1 tabIndex={-1} ref={h1}>
        Saved answers
      </h1>
      <p className="lead">Only answers you chose to keep. Deleting is permanent.</p>
      {body}
      {del && (
        <DeleteDialog
          busy={delBusy}
          failed={delFailed}
          onConfirm={confirmDelete}
          onClose={closeDialog}
        />
      )}
    </>
  );
}
