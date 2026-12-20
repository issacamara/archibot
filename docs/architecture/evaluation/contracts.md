# Evaluation v2 interface contract

Implement in the existing OpenAPI 3.1 contract and regenerate the TypeScript client with each endpoint change. All paths below are under /api except the private worker. JSON uses snake_case, UTC RFC 3339 timestamps, opaque IDs, existing error envelope and owner authentication. Reject unknown fields, duplicate or unknown item IDs and incompatible choices. Use 422 for invalid input, 404 for absent or inaccessible objects, 409 for state conflicts, 412 for stale If-Match and 429 with Retry-After for interactive quota. Return a fresh ETag on versioned reads and edits.

| Operation | Input and result |
|---|---|
| GET /evaluation/questions | bank_version and items with id, category, question, rubric, printed_pages, mode and optional case_type, expected_outcome and form. Exclude original_* fields. Derive missing modes as scenario for scenarios, otherwise study. |
| GET /models, POST /models/refresh | refreshed_at and models with id, provider, role compatibility, context, prices, availability and free status. Refresh daily and on demand. Revalidate before calls. Unknown prices never qualify for automatic fallback. |
| GET /settings, PUT /settings | Versioned answer_model, judge_model, favorites, free_fallbacks, paid_opt_in and question_ids. PUT requires If-Match. Defaults per decision 20. |
| POST /ask | Extend current input with optional answer_model. Expose requested and actual models and fallback reason. Keep existing embedding model. |
| POST /evaluations | Idempotency-Key plus bank_version, question_ids (1–70 unique), answer_model and judge_model. Transactionally snapshot settings, index and questions. Return 202 and Run. Same key and body return same run. Changed body conflicts. |
| GET /evaluations, GET /evaluations/{run} | Cursor history returns runs and next_cursor. Detail returns Run and single-run report per scoring-v2. |
| GET /evaluations/{run}/items/{id} | Item including question snapshot, attempts, evidence references, machine assessment and owner review. |
| POST /evaluations/{run}/actions | Idempotency-Key and action pause, resume, cancel or retry. Optional item_ids for retry. Return 202 and Run. Only failed or pending error stages qualify. |
| PATCH /evaluations/{run}/items/{id}/review | If-Match on review version. Partial verdict (pass, fail or null to clear) and note. Return updated review and final verdict. |
| DELETE /evaluations/{run} | Terminal run only. Return 204 after access revocation. Purge asynchronously and reject future writes. |

Run includes id, state, created_at, updated_at, configuration snapshot, bank_version, index_version, selected IDs, completed and pending counts, optional resume_at and error code. States are queued, running, paused, waiting_for_quota_reset, completed, completed_with_errors and cancelled. Paused and waiting reserve the active slot. Completed_with_errors can reacquire it for explicit retry. Cancelled cannot restart. Keep the in-flight lock until any outstanding response settles.

Item separates stage, response type, text, citations, ranked passage IDs and retrieval scores, index version, requested and actual model IDs and versions, fallback reasons, usage and cost when known, error kind, assessments and review. Validate judge JSON with response type, per-dimension score (0–100) or justified exclusion, reasons, evidence references, refusal or clarification finding, critical flags and ambiguity. The application computes verdicts and report totals per [scoring](scoring-v2.md). Record retrieval and generation failures separately.

## Private worker

POST /internal/evaluation-stage accepts queue OIDC only, with run_id, item_id, stage (answer or judge) and dispatch revision. A Firestore transaction records the desired task alongside each checkpoint. Use deterministic task names per revision. Use a recurring authenticated Cloud Tasks reconciliation task to check unsent intents and expired leases. Schedule its successor before acknowledgement and alert on a stale heartbeat. Acknowledge duplicate, stale or terminal work with 204. Retry transient infrastructure failure with 503. Atomically lease the current stage and fence stale writes. Before each external attempt recheck owner controls and reserve a UTC counter slot (total below 200 and evaluation below 150). Count retries and fallbacks. Never hold a transaction open during a provider call.

Commit the response and next intent together. On cancellation accept the outstanding result once, skip further work and mark unfinished stages unprocessed. Pause retains the next stage for explicit resume. On quota exhaustion schedule a new revision at the later applicable reset, respecting Retry-After or bounded backoff if unknown. Recheck controls on wake. Never spend money to bypass a wait. If the provider accepted a request but no response was durably saved, reconcile by provider ID if possible. Otherwise flag an uncertain attempt for explicit retry. Exactly-once external billing cannot be guaranteed.

Exclude the actual answer model and equivalent aliases from judge selection. If no independent compatible judge succeeds, keep the answer pending and advance. Retry judging against the pinned evidence only. Do not send rubrics or expected pages during generation.
