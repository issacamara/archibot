import type { ModelInfo } from "../api/client";

/** USD per million tokens, or a plain statement when a price is unknown. */
export function priceText(m: ModelInfo): string {
  if (m.free) return "Free";
  const per = (v?: number) => (v === undefined ? "unknown" : `$${+(v * 1e6).toPrecision(3)}`);
  if (m.prompt_price === undefined && m.completion_price === undefined) return "Price unknown";
  return `${per(m.prompt_price)} in / ${per(m.completion_price)} out per 1M tokens`;
}

export const contextText = (m: ModelInfo) =>
  m.context_length === undefined
    ? "Context unknown"
    : `${m.context_length.toLocaleString("en-US")} tokens`;

export const modelLabel = (m: ModelInfo) => `${m.name} (${m.provider})`;

/** Case-insensitive match on provider, name or id. */
export const matches = (m: ModelInfo, q: string) => {
  const needle = q.trim().toLowerCase();
  return !needle || `${m.provider} ${m.name} ${m.id}`.toLowerCase().includes(needle);
};

/** Human wording for ask.fallback_reason values listed in the contract. */
export const FALLBACK_WORDS: Record<string, string> = {
  unknown: "it is not in the model list",
  retired: "it is no longer offered",
  incompatible: "it cannot answer questions",
  paid_not_allowed: "paid models are not enabled in Settings",
  rate: "it hit a rate limit",
  server: "it had a server error",
  timeout: "it timed out",
  malformed: "it returned an unusable reply",
};

/** BR-024: dropdowns offer usable free models only, plus the current value so it never changes by itself. */
export const inDropdown = (m: ModelInfo, current: string) =>
  m.id === current || (m.free && m.available);
