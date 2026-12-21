import { vi } from "vitest";
import type { ModelInfo, Settings } from "../api/client";

export const model = (id: string, over: Partial<ModelInfo> = {}): ModelInfo => ({
  id,
  provider: id.split("/")[0],
  name: id.split("/")[1].replace(":free", ""),
  roles: ["answer", "judge"],
  context_length: 32000,
  prompt_price: 0,
  completion_price: 0,
  available: true,
  free: true,
  new: false,
  price_changed: false,
  ...over,
});

export const FREE_A = model("acme/alpha:free");
export const FREE_B = model("beta/bravo:free");
export const FREE_C = model("gamma/charlie:free");
export const PAID = model("delta/delta-pro", {
  free: false,
  prompt_price: 0.0000025,
  completion_price: 0.00001,
});
export const GONE = model("old/retired:free", { available: false });
export const ALL = [FREE_A, FREE_B, FREE_C, PAID, GONE];

export const SETTINGS: Settings = {
  answer_model: FREE_A.id,
  judge_model: FREE_B.id,
  favorites: [FREE_C.id],
  free_fallbacks: [FREE_B.id],
  paid_opt_in: false,
  question_ids: ["q1"],
  version: 3,
};

export type Call = { url: string; method: string; headers: Record<string, string>; body?: unknown };

/** Routes fetches by method and URL; each handler returns [status, body, headers]. */
export function routeFetch(
  handlers: Record<string, (call: Call) => [number, unknown?, Record<string, string>?]>,
) {
  const calls: Call[] = [];
  const fn = vi.fn(async (url: string, init: RequestInit = {}) => {
    const call: Call = {
      url,
      method: init.method ?? "GET",
      headers: (init.headers ?? {}) as Record<string, string>,
      body: init.body ? JSON.parse(init.body as string) : undefined,
    };
    calls.push(call);
    const h = handlers[`${call.method} ${url}`];
    if (!h) throw new Error(`unexpected fetch ${call.method} ${url}`);
    const [status, body, headers] = h(call);
    return new Response(body === undefined ? null : JSON.stringify(body), { status, headers });
  });
  vi.stubGlobal("fetch", fn);
  return calls;
}
