import type { components } from "./schema";

type Schemas = components["schemas"];
export type AskRequest = Schemas["AskRequest"];
export type AskResult = Schemas["AskResult"];
export type Citation = Schemas["Citation"];
export type EntryCreate = Schemas["EntryCreate"];
export type Entry = Schemas["Entry"];
export type EntryUpdate = Schemas["EntryUpdate"];

/** Non-2xx response; `code` is the contract Error.error value when the body had one. */
export class ApiError extends Error {
  constructor(
    readonly status: number,
    readonly code?: Schemas["Error"]["error"],
    message?: string,
  ) {
    super(message ?? `HTTP ${status}`);
  }
}

async function send<T>(method: string, path: string, body?: unknown): Promise<T> {
  const res = await fetch(path, {
    method,
    credentials: "same-origin",
    headers: { "Content-Type": "application/json" },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  if (!res.ok) {
    const err = (await res.json().catch(() => null)) as Partial<Schemas["Error"]> | null;
    throw new ApiError(res.status, err?.error, err?.message);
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
