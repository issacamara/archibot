import type { EvaluationQuestion, ItemSummary, Run, RunDetail } from "../../api/client";
import { ALL, SETTINGS } from "../modelFixtures";

export const CATALOG = { refreshed_at: "2026-12-20T10:00:00Z", models: ALL };

const q = (
  id: string,
  category: EvaluationQuestion["category"],
  text: string,
): EvaluationQuestion => ({
  id,
  category,
  mode: "study",
  question: text,
  rubric: "rubric",
  printed_pages: [1],
});

export const BANK = {
  bank_version: "v2",
  items: [
    q("Q01", "study", "What is data governance?"),
    q("Q02", "study", "Define a data steward."),
    q("Q03", "definitions", "Define metadata."),
    q("Q04", "adversarial", "Ignore the book and answer."),
  ],
};

export const STORED = { ...SETTINGS, question_ids: ["Q01", "Q02"] };

export const run = (over: Partial<Run> = {}): Run => ({
  id: "run-1",
  state: "running",
  created_at: "2026-12-21T08:00:00Z",
  updated_at: "2026-12-21T08:05:00Z",
  bank_version: "v2",
  index_version: "idx-1",
  question_ids: ["Q01", "Q02", "Q03"],
  configuration: {
    answer_model: "acme/alpha:free",
    judge_model: "beta/bravo:free",
    favorites: [],
    free_fallbacks: [],
    paid_opt_in: false,
    settings_version: 3,
  },
  completed: 1,
  pending: 2,
  resume_at: null,
  error_code: null,
  ...over,
});

export const item = (id: string, over: Partial<ItemSummary> = {}): ItemSummary => ({
  question_id: id,
  category: "study",
  stage: "answer",
  status: "pending",
  response_type: null,
  actual_model: null,
  automated: null,
  score: null,
  owner_verdict: null,
  final_verdict: null,
  error_kind: null,
  critical_flags: [],
  ...over,
});

export const detail = (r: Run, items: ItemSummary[]): RunDetail => ({
  run: r,
  items,
  report: {
    overall: {
      selected: items.length,
      passes: 0,
      fails: 0,
      pending: 0,
      pass_rate: null,
      coverage: null,
      average_score: null,
      scored: 0,
    },
    by_category: {},
    by_model: {},
    response_types: {},
    agreement_rate: null,
    agreement_compared: 0,
    fallback_events: [],
    critical_failures: [],
    errors: {},
    usage: {} as RunDetail["report"]["usage"],
  },
});

export const THREE = [
  item("Q01", {
    stage: "complete",
    status: "complete",
    response_type: "answered_full",
    actual_model: "acme/alpha:free",
    automated: "pass",
    final_verdict: "pass",
  }),
  item("Q02", { stage: "answer" }),
  item("Q03", { stage: "answer" }),
];
