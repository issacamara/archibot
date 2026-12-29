import { ApiError, type ItemSummary, type Run } from "../../api/client";

export type RunState = Run["state"];

/** Every state is named in words, never by colour alone (UX-027). */
export const STATE_LABEL: Record<RunState, string> = {
  queued: "Queued",
  running: "Running",
  paused: "Paused",
  waiting_for_quota_reset: "Waiting for quota reset",
  completed: "Completed",
  completed_with_errors: "Completed with errors",
  cancelled: "Cancelled",
};

export const isTerminal = (s: RunState) =>
  s === "completed" || s === "completed_with_errors" || s === "cancelled";

/** Contract error_kind values (worker.md), as sentences. */
export const ERROR_TEXT: Record<string, string> = {
  no_independent_judge: "No independent judge model was available.",
  judge_failed: "The judge model could not grade this answer.",
  missing_index: "The book index for this run could not be loaded.",
  missing_passage: "A retrieved passage could not be found.",
  not_independent: "The judge model was not independent of the answer model.",
  no_eligible_model: "No eligible answer model was available.",
  retrieval_failed: "Retrieving passages failed.",
  generation_failed: "The answer model failed.",
  generation_rejected: "The answer model reply was rejected.",
  uncertain_attempt: "A model call may or may not have completed, so it was not repeated.",
};
export const errorText = (kind: string | null) =>
  kind ? (ERROR_TEXT[kind] ?? `Stopped on an error (${kind}).`) : "";

export const STAGE_LABEL: Record<ItemSummary["stage"], string> = {
  answer: "Waiting to answer",
  judge: "Waiting to be judged",
  complete: "Answered and judged",
};

/** One plain phrase for an item's execution state, separate from any verdict. */
export function itemStatus(i: Pick<ItemSummary, "status" | "error_kind" | "stage">): string {
  if (i.status === "complete") return "Complete";
  if (i.status === "unprocessed") return "Not processed (run cancelled)";
  if (i.status === "failed") return "Failed";
  if (i.error_kind) return "Parked";
  return i.stage === "complete" ? "Pending" : STAGE_LABEL[i.stage];
}

/** An item the owner can retry: failed, or parked on an execution error. */
export const retryable = (i: Pick<ItemSummary, "status" | "error_kind">) =>
  i.status === "failed" || (i.status === "pending" && i.error_kind !== null);

/** An item with something to review: an answer is saved, or it stopped with a reason. */
export const reviewable = (i: ItemSummary) =>
  i.status === "complete" || i.status === "failed" || i.stage !== "answer" || i.error_kind !== null;

/** "2026-12-22 00:00:05 UTC" */
export function utcText(iso: string): string {
  const d = new Date(iso);
  return Number.isNaN(d.getTime()) ? iso : `${d.toISOString().slice(0, 19).replace("T", " ")} UTC`;
}

export const localText = (iso: string) => {
  const d = new Date(iso);
  return Number.isNaN(d.getTime()) ? iso : d.toLocaleString();
};

export const countText = (n: number, one: string, many = `${one}s`) =>
  `${n} ${n === 1 ? one : many}`;

export type Problem = { title: string; detail?: string };

/**
 * One wording per HTTP outcome. 409, 412 and 422 share the `validation` code, so the status
 * decides; the server message is shown when the status alone is not enough.
 */
export function problemFrom(e: unknown, what: string): Problem {
  if (!(e instanceof ApiError))
    return { title: `${what} failed.`, detail: "Check the connection and try again." };
  switch (e.status) {
    case 403:
      return { title: "Only the owner can use evaluations." };
    case 404:
      return { title: "That run no longer exists.", detail: "It may have been deleted." };
    case 409:
      return { title: "The run is not in a state that allows this.", detail: e.message };
    case 412:
      return { title: "The data changed elsewhere.", detail: "Reload and try again." };
    case 422:
      return { title: `${what} was refused.`, detail: e.message };
    case 429:
      return {
        title: "The daily model allowance is used up.",
        detail: e.retryAfter
          ? `It resets at 00:00 UTC, in about ${Math.max(1, Math.round(e.retryAfter / 60))} minutes.`
          : "It resets at 00:00 UTC.",
      };
    case 503:
      return e.code === "not_ready"
        ? { title: "The book index is not ready yet.", detail: "Try again in a few minutes." }
        : { title: "The service is busy.", detail: "Try again shortly." };
    default:
      return { title: `${what} failed.`, detail: "Try again." };
  }
}

/** The pass line the judge's score is compared with, before any rounding (scoring-v2). */
export const PASS_LINE = 80;

/**
 * Round half up to one decimal for display only, like the server's display_round. The pass
 * threshold is applied to the unrounded score, so 79.9999999 shows as 80.0 and still fails.
 */
export function round1(v: number): number {
  const s = String(v);
  return s.includes("e") ? Math.round(v * 10) / 10 : Number(`${Math.round(Number(`${s}e1`))}e-1`);
}

/**
 * "80.0", or "Not available". Where rounding lifts a failing score onto the pass line, the exact
 * value is added so the number never looks like a pass next to a fail.
 */
export function scoreText(score: number | null, display?: number | null): string {
  if (score === null) return "Not available";
  const shown = display ?? round1(score);
  const text = shown.toFixed(1);
  return score < PASS_LINE && shown >= PASS_LINE ? `${text} (exact ${score})` : text;
}

/** "85.7%" for a 0-1 rate; unavailable rates say so instead of showing zero. */
export const rateText = (r: number | null) =>
  r === null ? "Not available" : `${round1(r * 100).toFixed(1)}%`;

export const OUTCOME_LABEL: Record<string, string> = {
  pass: "Pass",
  fail: "Fail",
  needs_review: "Needs review",
  incomplete: "Incomplete",
};
export const outcomeText = (o: string | null | undefined) =>
  o ? (OUTCOME_LABEL[o] ?? o) : "Not graded yet";

/** "answered_full" -> "Answered full" (contract values are shown as plain words). */
export const humanize = (s: string) => {
  const t = s.replace(/_/g, " ");
  return t[0].toUpperCase() + t.slice(1);
};

/**
 * Why an automated fail failed, for the list rows, which carry no reasons. A critical flag is
 * a failure at any score; a score under the line is "below 80" even when it displays as 80.0.
 */
export function failReason(i: {
  automated: ItemSummary["automated"];
  score: number | null;
  critical_flags: string[];
}): string {
  if (i.automated !== "fail") return "";
  if (i.critical_flags.length) return `Critical failure: ${i.critical_flags.join("; ")}.`;
  if (i.score !== null && i.score < PASS_LINE)
    return `Failed: the score is below ${PASS_LINE} before rounding.`;
  return "Failed: a required criterion or the evidence check was not met. Open the review for the reasons.";
}
