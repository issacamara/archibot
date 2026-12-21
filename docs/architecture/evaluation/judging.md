# Judging stage implementation notes (issue #95)

Implements the judging half of [design v2](design-v2.md) (BR-018, BR-022) in `archivist/judging.py`. No contract, OpenAPI or type change: judge output is stored in the existing item `assessment` field and the API surface belongs to #96/#97.

- **Isolation.** The rubric, case type and expected outcome are read from the item's question snapshot and appear only in the judge prompt. `answer.build_prompt` has no parameter for them.
- **Evidence.** Passages are reloaded by saved ID from the answer attempt's pinned index version (`pinned_retriever_loader`), never the current index. Question, response, citations and passages are HTML-escaped data inside tags. A missing index object or passage records a pending `missing_index` or `missing_passage` attempt without a model call or quota use.
- **Judge selection.** `selection.plan("judge", ...)` excludes the actual answer model and its aliases (also after answer fallback). With no independent compatible judge the item stays pending (`no_independent_judge`). Each attempt, retry and fallback reserves an evaluation counter slot through `routed.generate(scope="evaluation")`. Requested and actual judge IDs and fallback reasons are saved on the attempt. Quota exhaustion propagates to the worker for resumption.
- **Strict validation.** A per-item schema requires exactly the group's dimensions, scores 0-100 (no booleans, strings or NaN), a score or a justified exclusion, evidence references among the retrieved passages, the saved response type, a refusal finding for refusals, bounded text, no unknown keys. A failure counts as a malformed attempt (next free judge, then pending `judge_failed`).
- **Scoring.** The validated JSON converts to `scoring.Assessment`; `score_item` computes the automated outcome, stored beside the judge JSON under `automated`.
- **Judge-only retry.** `judge_item` on an item still at stage `judge` repeats only the judge. Answer attempts are never regenerated or altered, and a stale concurrent write is fenced by the item revision.

No Archify visual changes: the class and component diagrams already show Assessment and the worker's judge call. Archify is not installed here.
