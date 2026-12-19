# ADR-010: Paid OpenRouter embedding model (bge-m3 at 768 dimensions)

## Identity and status

- ID: ADR-010-paid-openrouter-embedding-model
- Owner: sf-architect-agent (author); decision: repository owner at the architecture gate
- Status: Proposed (needs the human architecture decision on the PR head)
- Owner direction: chat, 2026-12-05 ("option 2"): replace the free embedding model with a cheap paid OpenRouter embedding model, keep OpenRouter free models for generation. The model choice below is the architect's recommendation within that direction.
- Amends: [ADR-008](ADR-008-openrouter-free-models.md), its embeddings clause only (and its "no model spend" consequence). Generation, the key, the transport and the data-use paragraph for generation stay as in ADR-008
- Related: [SAD](../sad-archibot.md), issue #61, #55, #24, #62 (follow-up), ADR-002, ADR-007, BR-002, BR-011, BR-012

## Context

Dev ingest `archivist-ingest-l4gt8` failed in 36 s: the first embedding batch got HTTP 422 "input rejected by content safety screening" from `nvidia/nemotron-3.5-embed-1b:free`. Evidence gathered 2026-12-05 with the owner's stored key (statuses and lengths only):

- DAMA-DMBOK PDF, 628 pages, 749 chunks of 350 words. Single-chunk calls to the free 1B model were rejected about 15 percent of the time (9 of 60, 5 of 40). Halves of a rejected chunk sometimes pass, sometimes not, so the screening is erratic and splitting is not a fix. 429 also seen. The free 8B model was worse (12 of 40). OpenRouter lists only these NVIDIA free embedding models (the third ended 2026-11-23), so no free alternative exists. A 100-chunk batch fails whole, so a full book would almost never complete.
- Paid candidates with `dimensions: 768`, all HTTP 200 with length 768, and all accepted the 5 chunks the free model rejected:

| Model | Native dims | Context | Price per token (USD) | Whole book (about 400k tokens) |
| --- | --- | --- | --- | --- |
| `baai/bge-m3` | 1024 | 8194 | 0.00000001 | about 0.004 |
| `google/gemini-embedding-001` | 3072 | not probed | 0.00000015 | about 0.06 |
| `thenlper/gte-base` | 768 | 512 | 0.000000005 | about 0.002 |

The OpenRouter model page for `baai/bge-m3` (read 2026-12-05) lists two providers (Parasail, DeepInfra) at 0.01 USD per million tokens and shows no data policy. A 350-word chunk is roughly 450 to 550 tokens.

## Decision

- Embeddings default: `embedding_model_id = baai/bge-m3`, requested with `dimensions: 768`, L2-normalised, same text format for passages and questions. `EMBEDDING_DIMS` stays 768, so the index contract (ADR-002, `archibot.index`), the manifest check and the code need no change. It is Terraform configuration only: `embedding_model_id` through `DEV_TF_EXTRA_VARS` and later `PROD_TF_EXTRA_VARS`, then Deploy and one re-ingest (vectors from different models are not comparable; `/health` answers 503 `embedding_mismatch` until then).
- Generation is unchanged: free OpenRouter models, primary and fallback as in ADR-008.
- Retrieval-quality gate (before this is called done, evidence in issue #24). Claims that are supported: bge-m3 is a multilingual retrieval model with 8194 context, far above the chunk size, and it passed the five chunks the free model rejected. Claims that are not supported and are therefore checked, not assumed: (a) bge-m3 is not documented as trained for shortened vectors, and OpenRouter does not say how a provider applies `dimensions`, so 1024 reduced to 768 may cost some recall (the Gemini model is documented by Google as trained for reduced sizes, which is why it is the named alternative); (b) the two providers may behave differently. The gate: after the dev ingest the owner's known questions (the set used for issue #24, at least 10 with known page answers) return the expected passage in the top `ASK_TOP_K`, and every index vector has length 768 (the ingest already records `embedding_dims`; the manifest must show 768 and the chosen model). If bge-m3 fails the gate, switch `embedding_model_id` to `google/gemini-embedding-001` (same 768 dimensions, config only, one more re-ingest, about 0.06 USD) and repeat the gate. `thenlper/gte-base` is not chosen: its 512-token context leaves little margin for 350-word chunks.
- Content screening: the paid route accepted the five failing chunks, but a paid provider could also reject text. A rejected batch still fails the ingest run (no silent skipping of passages, so coverage stays complete and BR-002 citations stay valid); progress is saved and the run is re-run (runbook section 5). Operators need the cause visible: issue #62 logs the HTTP status of a `Rejected` error (see below).

## BR-011 and BR-012

- BR-011 (BRD) says: no spending cap for the trial, spend reported after the trial, a recurring ceiling set by the owner afterwards and then respected (AC-014). It does not require free-only models. The free-only rule is an architecture-level decision of ADR-007 and ADR-008 ("no paid model in the answer path", SAD cost row and T9). This ADR is the owner-approved exception to that decision for embeddings, so the SAD is updated; no BRD change is needed and none is proposed. If the owner wants the BRD to also carry "model spend stays under a stated amount", that is a business-gate item, not required by this change; the interim ceiling is set below and the recurring ceiling stays deferred (A9).
- Spend reporting for AC-014: the OpenRouter key's usage in the OpenRouter activity page is the spend source, in addition to the GCP billing report.
- BR-012 (A2, owner statement on sending passages to an external model) covers external models in general. The new recipients of the full book text and the questions are the bge-m3 providers behind OpenRouter instead of NVIDIA. The owner should confirm that the A2 statement stands for this change; it is the owner's statement, not a legal conclusion.

## Data use and risk

- What OpenRouter documents (read 2026-12-05, not a legal conclusion): it does not store prompts or responses unless the account opts in to input and output logging (off by default) or content is flagged as potential child sexual abuse material; it keeps metadata (token counts, latency); use of inputs and outputs to improve OpenRouter is an opt-in account setting, off by default; "ZDR only" in the privacy settings excludes endpoints that keep prompts for abuse prevention; the provider routing setting `data_collection: "deny"` limits routing to providers that do not collect user data (default `allow`, which permits providers that may store prompts and train on them); `zdr: true` limits routing to Zero Data Retention endpoints. The provider data policies of Parasail and DeepInfra were not read, and the routing docs do not say whether these settings apply to the embeddings endpoint.
- Consequence: paid does not by itself mean no retention at the provider. The owner should (1) check the Parasail and DeepInfra data policies on OpenRouter and (2) decide whether to set the account privacy settings to deny data collection. That setting affects routing for the whole account, including the free generation models (free providers log, per ADR-008), so a strict setting can make the free generation models unavailable. Whether to send `provider.data_collection = "deny"` on embedding requests only is not decided here: it is an implementation option to test first (if the endpoint ignores it, it gives false comfort) and is left to the owner as an open question.
- Availability: two providers instead of one free endpoint with erratic screening; paid models can still be withdrawn (runbook `model_withdrawn` line, re-ingest needed).

## Cost ceiling and spend guard

- Expected spend: about 0.004 USD for one full-book ingest with bge-m3 (about 0.06 USD with the Gemini fallback), query embeddings negligible (one short text per ask, at most `ask_daily_limit` per day). Free generation models cost nothing. Even ten re-ingests stay under 1 USD.
- Spend guard, owner action in OpenRouter (not in this repository, no Terraform): put a small prepaid balance on the account and set a credit limit on the `archibot` API key (a few USD; an OpenRouter key credit limit is a documented per-key setting, confirm the exact options in the dashboard). Once the limit is reached the key's paid calls fail with 402 (ADR-008 maps this to `Rejected`; embeddings then fail, asks answer `busy` for lack of query embeddings, and the ingest stops with saved progress). The GCP 5 EUR budget alert does not see OpenRouter spend. A leaked key is bounded by the same limit (SAD T11).
- Interim recurring ceiling: the key limit is the interim ceiling until the owner states the recurring ceiling after the trial (BR-011, A9).

## Alternatives and consequences

- `google/gemini-embedding-001`: documented reduced-size training and a larger chunk of budget (about 15 times the price, still cents). Kept as the named configuration alternative and the fallback if the retrieval gate fails.
- `thenlper/gte-base`: cheapest, native 768, but 512-token context; rejected.
- Free NVIDIA 8B: worse rejection rate; rejected. Free 1B with retry or splitting: rejection is erratic and per chunk, so it cannot give complete, reproducible coverage; rejected.
- Skip rejected chunks and carry on: silent holes in the book; rejected (BR-002).
- Paid Gemini API key direct (ADR-007 upgrade path 1) or Vertex AI (#40): not chosen by the owner; mixing providers is not supported by `model_backend`.
- Consequences: a small, bounded model spend (the first since ADR-007); BR-011 unchanged; one re-ingest; the OpenRouter key now needs credit and a limit; the data path for the book text moves from NVIDIA free to two paid providers with policies still to be checked by the owner.

## Follow-up (separate implementation issue)

Issue #62 (label enhancement): when ingest handles a `Rejected` model error it logs the HTTP status and the model id (for example `status=422 model=<id>`), without the input text, the response body or the key. Today only the class name is logged, which hid this failure.

## Verification and approval

At implementation and dev deployment: set `embedding_model_id` through `DEV_TF_EXTRA_VARS`, run Deploy dev (the env is rolled with the revision, ADR-009), run the ingest job and check that the manifest shows `baai/bge-m3` and 768 dimensions, run `/health` (200, `embedding_model` equal to the setting) and the retrieval-quality gate above, and check that the OpenRouter key's limit is set. Evidence goes to issue #24. Applicable decision: the human architecture decision on this PR head. No code or contract changes, so no new automated test is required beyond the existing embedding-mismatch and transport tests.
