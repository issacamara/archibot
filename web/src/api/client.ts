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
