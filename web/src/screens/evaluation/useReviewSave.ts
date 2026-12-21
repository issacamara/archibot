import { useCallback, useEffect, useRef, useState } from "react";
import {
  ApiError,
  getItem,
  saveReview,
  type EvaluationItem,
  type Review,
  type ReviewUpdate,
} from "../../api/client";
import { problemFrom } from "./evalText";

/** A note is saved this long after the owner stops typing; a verdict is saved at once. */
export const NOTE_PAUSE_MS = 800;

type Verdict = Review["verdict"];
export type Draft = { verdict: Verdict; note: string };
type Touched = { verdict: boolean; note: boolean };

export type SaveStatus =
  | { kind: "idle" } // nothing unsaved, nothing saved yet
  | { kind: "saved" }
  | { kind: "pending" } // an edit waits for the pause (notes) or for the running save to end
  | { kind: "saving" }
  | { kind: "conflict"; working?: boolean; failed?: string } // 412: edits kept, owner chooses
  | { kind: "refused"; message: string } // 400, 422, 429: edits kept, owner can retry
  | { kind: "unsure" } // the outcome is unknown (network, 5xx, 408, 425, 503)
  | { kind: "blocked"; message: string }; // 403, 404: saving cannot work here

export type ReviewState = {
  review: Review; // what the server holds (the baseline and its ETag)
  draft: Draft; // what the owner sees and edits
  touched: Touched; // fields the owner edited since the baseline was set
  status: SaveStatus;
};

/** The fields the owner changed and the server does not hold yet, or null. Verdict goes first. */
export function patchOf(x: Pick<ReviewState, "review" | "draft" | "touched">): ReviewUpdate | null {
  const patch: ReviewUpdate = {};
  if (x.touched.verdict && x.draft.verdict !== x.review.verdict) patch.verdict = x.draft.verdict;
  if (x.touched.note && x.draft.note !== x.review.note) patch.note = x.draft.note;
  return "verdict" in patch || "note" in patch ? patch : null;
}

/**
 * Keep the owner's edits over a newer server review. A field the owner touched stays theirs
 * unless the server now holds the same value; every other field follows the server.
 */
function rebase(x: ReviewState, review: Review): ReviewState {
  const touched = {
    verdict: x.touched.verdict && x.draft.verdict !== review.verdict,
    note: x.touched.note && x.draft.note !== review.note,
  };
  return {
    ...x,
    review,
    touched,
    draft: {
      verdict: touched.verdict ? x.draft.verdict : review.verdict,
      note: touched.note ? x.draft.note : review.note,
    },
  };
}

const blocking = (s: SaveStatus) => s.kind === "conflict" || s.kind === "blocked";

/**
 * Autosave of the owner's verdict and note with optimistic concurrency (BR-018, UX-022).
 * One request at a time; edits made while it runs are sent after it. A 412 never drops edits.
 * An unknown outcome (network, 5xx, 408, 425, 503) keeps the exact request for an immediate
 * identical retry only: any other attempt first re-reads the item, so a save that did land is
 * never mistaken for someone else's change and an old version is never reused.
 */
export function useReviewSave(
  runId: string,
  itemId: string,
  initial: Review,
  onItem: (item: EvaluationItem) => void,
) {
  const [state, setState] = useState<ReviewState>(() => ({
    review: initial,
    draft: { verdict: initial.verdict, note: initial.note },
    touched: { verdict: false, note: false },
    status: { kind: "idle" },
  }));
  const ref = useRef(state);
  const alive = useRef(true);
  const busy = useRef(false); // a save or a reload is in flight
  const edits = useRef(0); // counts the owner's edits, to tell new ones from an echo
  const timer = useRef<ReturnType<typeof setTimeout> | undefined>(undefined);
  const unknown = useRef<string | null>(null); // the request whose outcome is not known
  const onItemRef = useRef(onItem);
  const again = useRef<() => Promise<void>>(async () => undefined); // the latest flush

  const put = useCallback((next: ReviewState) => {
    ref.current = next;
    if (alive.current) setState(next);
  }, []);
  const status = useCallback((s: SaveStatus) => put({ ...ref.current, status: s }), [put]);

  const adopt = useCallback(
    (item: EvaluationItem, forget = false) => {
      const x = ref.current;
      const base = forget ? { ...x, touched: { verdict: false, note: false } } : x;
      put(rebase(base, item.review));
      onItemRef.current(item);
    },
    [put],
  );

  const flush = useCallback(async (): Promise<void> => {
    clearTimeout(timer.current);
    if (busy.current || !alive.current) return; // the running save re-checks for newer edits
    let x = ref.current;
    if (blocking(x.status)) return;
    let patch = patchOf(x);
    if (!patch) {
      if (x.status.kind === "pending") status({ kind: "saved" });
      return;
    }
    busy.current = true;
    status({ kind: "saving" });
    const sig = () => `${ref.current.review.version}:${JSON.stringify(patch)}`;
    try {
      if (unknown.current !== null && unknown.current !== sig()) {
        // Not the identical retry: learn what the server really holds before sending anything.
        const fresh = await getItem(runId, itemId);
        if (!alive.current) return;
        unknown.current = null;
        adopt(fresh);
        x = ref.current;
        patch = patchOf(x);
        if (!patch) {
          status({ kind: "saved" });
          return;
        }
      }
      const sent = sig();
      const was = unknown.current === sent;
      const seen = edits.current;
      try {
        const review = await saveReview(runId, itemId, patch, x.review.version);
        unknown.current = null; // a reply that arrives after unmount still advances the version
        // Only edits made while the request ran are still to send. If the server answered with
        // something else for what we sent, the server's review stands (never resend in a loop).
        const next = rebase(ref.current, review);
        const more = edits.current !== seen && patchOf(next);
        put(
          more
            ? { ...next, status: { kind: "pending" } }
            : {
                ...next,
                draft: { verdict: review.verdict, note: review.note },
                touched: { verdict: false, note: false },
                status: { kind: "saved" },
              },
        );
        if (!alive.current) {
          // The screen was left while this ran: send what was typed meanwhile, once, on the
          // fresh version. Failures, 412 and unknown outcomes are not retried after leaving.
          const rest = patchOf(ref.current);
          if (rest)
            void saveReview(runId, itemId, rest, ref.current.review.version).catch(() => undefined);
          return;
        }
      } catch (e) {
        if (!alive.current) return;
        const code = e instanceof ApiError ? e.status : 0;
        if (code === 412) {
          unknown.current = null;
          if (was) {
            // Our own earlier attempt may have landed: if the server already holds our edits
            // there is no conflict to resolve.
            const fresh = await getItem(runId, itemId);
            if (!alive.current) return;
            adopt(fresh);
            status(patchOf(ref.current) ? { kind: "conflict" } : { kind: "saved" });
          } else status({ kind: "conflict" });
        } else if (code === 0 || code >= 500 || code === 408 || code === 425) {
          unknown.current = sent;
          status({ kind: "unsure" });
        } else {
          unknown.current = null;
          const p = problemFrom(e, "Saving the review");
          if (code === 403 || code === 404)
            status({ kind: "blocked", message: `${p.title} ${p.detail ?? ""}`.trim() });
          else if (code === 400 || code === 422)
            status({ kind: "refused", message: e instanceof ApiError ? e.message : p.title });
          else status({ kind: "refused", message: `${p.title} ${p.detail ?? ""}`.trim() });
        }
      }
    } catch (e) {
      // Re-reading the item failed: nothing was sent. Edits stay, and the owner can retry.
      if (!alive.current) return;
      if (e instanceof ApiError && (e.status === 403 || e.status === 404)) {
        const p = problemFrom(e, "Reloading the review");
        status({ kind: "blocked", message: `${p.title} ${p.detail ?? ""}`.trim() });
      } else status({ kind: "unsure" });
    } finally {
      busy.current = false;
    }
    // Edits made while the save ran: a verdict goes now, a note after the usual pause.
    const y = ref.current;
    if (alive.current && y.status.kind === "pending") {
      if (y.touched.verdict && y.draft.verdict !== y.review.verdict) void again.current();
      else timer.current = setTimeout(() => void again.current(), NOTE_PAUSE_MS);
    }
  }, [runId, itemId, adopt, put, status]);

  const edit = useCallback(
    (field: "verdict" | "note", value: Verdict | string) => {
      const x = ref.current;
      edits.current += 1;
      const next: ReviewState = {
        ...x,
        draft: { ...x.draft, [field]: value },
        touched: { ...x.touched, [field]: true },
      };
      if (blocking(x.status)) {
        put(next); // kept, and sent once the owner resolves the conflict
        return;
      }
      put({ ...next, status: busy.current ? x.status : { kind: "pending" } });
      clearTimeout(timer.current);
      if (field === "verdict") void flush();
      else timer.current = setTimeout(() => void flush(), NOTE_PAUSE_MS);
    },
    [put, flush],
  );

  /** Re-read the item after a 412: keep the owner's edits and send them, or drop them. */
  const recover = useCallback(
    async (keep: boolean) => {
      if (busy.current) return;
      busy.current = true;
      status({ kind: "conflict", working: true });
      try {
        const fresh = await getItem(runId, itemId);
        if (!alive.current) return;
        unknown.current = null;
        adopt(fresh, !keep);
        status({ kind: "idle" });
      } catch (e) {
        if (!alive.current) return;
        const p = problemFrom(e, "Reloading the review");
        if (e instanceof ApiError && (e.status === 403 || e.status === 404))
          status({ kind: "blocked", message: `${p.title} ${p.detail ?? ""}`.trim() });
        else status({ kind: "conflict", failed: `${p.title} ${p.detail ?? ""}`.trim() });
        return;
      } finally {
        busy.current = false;
      }
      if (keep) await flush();
    },
    [runId, itemId, adopt, status, flush],
  );

  useEffect(() => {
    onItemRef.current = onItem;
    again.current = flush;
  });

  useEffect(() => {
    alive.current = true;
    const hide = () => document.visibilityState === "hidden" && void flush();
    // Closing the tab with an unsaved or running save asks first.
    const leave = (e: BeforeUnloadEvent) => {
      if (patchOf(ref.current) || busy.current) e.preventDefault();
    };
    document.addEventListener("visibilitychange", hide);
    window.addEventListener("beforeunload", leave);
    return () => {
      alive.current = false;
      clearTimeout(timer.current);
      document.removeEventListener("visibilitychange", hide);
      window.removeEventListener("beforeunload", leave);
      // Leaving the screen with a note still waiting for its pause sends it once, fire and forget.
      const x = ref.current;
      const patch = patchOf(x);
      if (patch && !busy.current && !blocking(x.status) && x.status.kind !== "refused")
        void saveReview(runId, itemId, patch, x.review.version).catch(() => undefined);
    };
  }, [flush, runId, itemId]);

  return {
    state,
    setVerdict: (v: Verdict) => edit("verdict", v),
    setNote: (t: string) => edit("note", t),
    saveNow: () => void flush(),
    keepEdits: () => void recover(true),
    discard: () => void recover(false),
  };
}
