import type { components } from "./schema";

type Schemas = components["schemas"];
export type AskRequest = Schemas["AskRequest"];
export type AskResult = Schemas["AskResult"];
export type Citation = Schemas["Citation"];
export type EntryCreate = Schemas["EntryCreate"];
export type Entry = Schemas["Entry"];
export type EntryUpdate = Schemas["EntryUpdate"];
export type ModelInfo = Schemas["ModelInfo"];
export type ModelCatalog = Schemas["ModelCatalog"];
export type Settings = Schemas["Settings"];
export type SettingsUpdate = Schemas["SettingsUpdate"];
export type EvaluationQuestion = Schemas["EvaluationQuestion"];
export type QuestionBank = Schemas["QuestionBank"];
export type Run = Schemas["Run"];
export type RunPage = Schemas["RunPage"];
export type RunDetail = Schemas["RunDetail"];
export type ItemSummary = Schemas["ItemSummary"];
export type EvaluationStart = Schemas["EvaluationStart"];
export type EvaluationAction = Schemas["EvaluationAction"];
export type EvaluationItem = Schemas["EvaluationItem"];
export type Attempt = Schemas["Attempt"];
export type ItemScore = Schemas["ItemScore"];
export type DimensionResult = Schemas["DimensionResult"];
export type Review = Schemas["Review"];
export type ReviewUpdate = Schemas["ReviewUpdate"];
export type Report = Schemas["Report"];
export type Tally = Schemas["Tally"];

/** Non-2xx response; `code` is the contract Error.error value when the body had one. */
export class ApiError extends Error {
  constructor(
    readonly status: number,
    readonly code?: Schemas["Error"]["error"],
    message?: string,
    /** Seconds from the Retry-After header, when the server sent a valid one. */
    readonly retryAfter?: number,
  ) {
    super(message ?? `HTTP ${status}`);
  }
}

async function send<T>(
  method: string,
  path: string,
  body?: unknown,
  headers: Record<string, string> = {},
): Promise<T> {
  const res = await fetch(path, {
    method,
    credentials: "same-origin",
    headers: { "Content-Type": "application/json", ...headers },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  if (!res.ok) {
    const err = (await res.json().catch(() => null)) as Partial<Schemas["Error"]> | null;
    const wait = Number(res.headers.get("Retry-After"));
    throw new ApiError(
      res.status,
      err?.error,
      err?.message,
      Number.isInteger(wait) && wait > 0 ? wait : undefined,
    );
  }
  return res.status === 204 ? (undefined as T) : ((await res.json()) as T);
}

export const ask = (req: AskRequest) => send<AskResult>("POST", "/api/ask", req);
export const createEntry = (req: EntryCreate) => send<Entry>("POST", "/api/entries", req);
export const listEntries = () => send<Entry[]>("GET", "/api/entries");
export const updateEntry = (id: string, req: EntryUpdate) =>
  send<Entry>("PATCH", `/api/entries/${encodeURIComponent(id)}`, req);
export const deleteEntry = (id: string) =>
  send<void>("DELETE", `/api/entries/${encodeURIComponent(id)}`);
export const listModels = () => send<ModelCatalog>("GET", "/api/models");
export const refreshModels = () => send<ModelCatalog>("POST", "/api/models/refresh");
export const getSettings = () => send<Settings>("GET", "/api/settings");
/** The Settings version is the ETag, so If-Match is built from it as a quoted integer. */
export const saveSettings = (req: SettingsUpdate, version: number) =>
  send<Settings>("PUT", "/api/settings", req, { "If-Match": `"${version}"` });

export const listQuestions = () => send<QuestionBank>("GET", "/api/evaluation/questions");
/** Same key and body return the same run, so a retried start never creates a second one. */
export const startRun = (req: EvaluationStart, key: string) =>
  send<Run>("POST", "/api/evaluations", req, { "Idempotency-Key": key });
export const listRuns = (cursor?: string | null) =>
  send<RunPage>("GET", `/api/evaluations${cursor ? `?cursor=${encodeURIComponent(cursor)}` : ""}`);
export const getRun = (id: string) =>
  send<RunDetail>("GET", `/api/evaluations/${encodeURIComponent(id)}`);
export const runAction = (id: string, req: EvaluationAction, key: string) =>
  send<Run>("POST", `/api/evaluations/${encodeURIComponent(id)}/actions`, req, {
    "Idempotency-Key": key,
  });
export const deleteRun = (id: string) =>
  send<void>("DELETE", `/api/evaluations/${encodeURIComponent(id)}`);
export const getItem = (runId: string, itemId: string) =>
  send<EvaluationItem>(
    "GET",
    `/api/evaluations/${encodeURIComponent(runId)}/items/${encodeURIComponent(itemId)}`,
  );
/** The review version is the ETag, so If-Match is built from it as a quoted integer. */
export const saveReview = (runId: string, itemId: string, req: ReviewUpdate, version: number) =>
  send<Review>(
    "PATCH",
    `/api/evaluations/${encodeURIComponent(runId)}/items/${encodeURIComponent(itemId)}/review`,
    req,
    { "If-Match": `"${version}"` },
  );
