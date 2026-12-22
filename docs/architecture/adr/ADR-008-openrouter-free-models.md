# ADR-008: OpenRouter free models for generation and embeddings

## Identity and status

- ID: ADR-008-openrouter-free-models
- Owner: sf-architect-agent (author); decision: repository owner at the architecture gate
- Status: Proposed (needs the human architecture decision on the PR head)
- Amends: [ADR-007](ADR-007-free-gemini-api-primary-and-fallback.md). With `model_backend = "openrouter"` this ADR replaces ADR-007's generation and embeddings clauses; ADR-007 stays valid for `gemini_api` and `vertex`
- Amended by: [ADR-010](ADR-010-paid-openrouter-embedding-model.md) (embeddings model: the free NVIDIA embedding model failed content screening; a paid OpenRouter embedding model replaces it)
- Related: [SAD](../sad-archibot.md), issue #55, ADR-002, BR-002, BR-011, BR-012, T13

## Context

The first dev ingest (issue #24) failed at embedding. The Gemini key first used returned 402 Payment Required, a replacement key returned 429 (quota), so no index exists and `/health` answers 503. ADR-007 assumed the free Gemini tier covers embeddings; that did not hold for the owner's keys. The owner decided (2026-12-05) to use free OpenRouter models for generation and embeddings.

Probes on 2026-12-05 with the owner's key (output limited to HTTP status, lengths and JSON validity):

Embeddings (`POST https://openrouter.ai/api/v1/embeddings`; fields `model`, `input`, `dimensions`; no query/document parameter):

| Model | Result | Native length | With `dimensions: 768` |
| --- | --- | --- | --- |
| `nvidia/nemotron-3.5-embed-1b:free` | 200 | 2048 | 200, 768 |
| `nvidia/nemotron-3.5-embed-8b:free` | 200 | 4096 | 200, 768 |
| `nvidia/nemotron-3-embed-1b:free` | 410, end of life 2026-11-23 | n/a | n/a |

Generation (`POST /api/v1/chat/completions`, a two-passage question asking for `{answer, chunk_ids}`):

| Model | `json_schema` | `json_object` |
| --- | --- | --- |
| `nvidia/nemotron-3.5-super-vl:free` | valid, 1.5 s | valid, 2.2 s |
| `baidu/ernie-5.5-flash-preview:free` | valid, 1.2 s | valid, 0.9 s |
| `particle-ai/particle-1:free` | valid, 5.4 s | valid, 6.9 s |
| `google/gemma-4-26b-a4b-it:free` | invalid JSON | client error |
| `google/gemma-4-31b-it:free` | 503 provider error | 504 timeout |

The code keeps `EMBEDDING_DIMS = 768`, so the index and runtime contract (ADR-002, `archibot.index`) need no change. Free endpoints are rate limited (numbers not published) and free providers log inputs; the NVIDIA free endpoint says it uses them to improve NVIDIA products and asks not to send confidential or personal data.

## Decision

- New value `openrouter` for the existing Terraform variable `model_backend` (allowed values become `gemini_api`, `vertex`, `openrouter`), exported as `MODEL_BACKEND` as today. One backend covers generation and embeddings; there is no mixed-provider mode.
- Generation: primary `nvidia/nemotron-3.5-super-vl:free`, fallback `baidu/ernie-5.5-flash-preview:free` (`primary_model_id`, `fallback_model_id`). `particle-ai/particle-1:free` is the configured alternative fallback. Same fallback rules, timeouts (primary 20 s, fallback 30 s), backoff flags, `busy`, daily ask cap and server-built citations as ADR-007. Structured output is requested with `response_format` `json_schema` (strict); the reply is always parsed and validated by the existing schema check, and a malformed reply counts as a failure that triggers the fallback. Chunk IDs the model returns are still kept only if they were in the retrieved set (BR-002).
- Embeddings: one model for index and queries, `nvidia/nemotron-3.5-embed-1b:free` by default (`embedding_model_id`; the 8B model is a configuration alternative), requested with `dimensions: 768`, L2-normalised as today. The manifest still records model and dims and the app still refuses an index whose model differs. The same text format is embedded for passages and questions because the API has no task parameter; retrieval quality on known questions is checked after the first ingest (issue #24 evidence).
- Key: secret container `openrouter-api-key` created by Terraform without a value (the owner adds the version, as for `gemini-api-key`), injected as `OPENROUTER_API_KEY` into the service and the ingest job only when the secret is ready and the backend is `openrouter`. Never logged or sent to the browser; the `gemini-api-key` secret is unused with this backend.
- New OpenRouter transport in `archibot.models` implementing generation and embeddings: HTTP 429 maps to `rate`/`quota`, 5xx and timeouts to `server`/`timeout`, 402/403/410 and other 4xx to a non-retryable `Rejected` (a 410 or 404 means the model was withdrawn and is logged as such, without the input). No input, output or key is logged.

## Data use and risk

- Under the free endpoint terms, the ingested book text, every asked question and the retrieved passages sent for generation go to the free providers (NVIDIA through OpenRouter for the primary and the embeddings; Baidu for the fallback) and may be logged or used to improve their products. This differs from ADR-007, where Google's EEA terms say content is not used to improve its products. The owner accepts this for personal single-user use of their own copy, with the A2 statement (BR-012) unchanged. This is the owner's decision, not a legal conclusion. The owner must also allow the use of free models in the OpenRouter account's privacy settings.
- Availability: free models have few providers and are withdrawn without notice (the earlier embedding model ended on 2026-11-23, and one fallback is a preview model). Generation falls back, then `busy`. Changing the embedding model needs one re-ingest because vectors from different models are not comparable.
- Quality and limits: free models are unmeasured for this grounded-answer task and their rate limits are unpublished. Quality is checked on known questions after the first ingest; if limits or quality are not enough, change the model IDs to paid OpenRouter models (same code, cents for this workload) or use the paid Gemini path.

## Alternatives and consequences

- Paid Gemini API key (ADR-007 upgrade path 1): same models and no code change, small cost; not chosen.
- Paid cheap OpenRouter models: same transport and one variable apart; the fallback if the free models are withdrawn, too weak or the logging is unacceptable.
- Vertex AI (issue #40): compliant and billed through GCP, but a larger change; stays open.
- Gemini generation with OpenRouter embeddings: smaller change but two providers; not chosen because the owner asked for OpenRouter for both.
- Consequences: no model spend; a third-party data flow to free providers; `busy` periods when free models fail; dependence on free models that may disappear.

## Verification and approval

Verification at implementation: unit tests for the transport (200, 429, 5xx, 402, 410, malformed JSON, timeout, no logging of inputs or key), fallback behaviour with the OpenRouter models, config validation for `model_backend = "openrouter"`, a dev ingest and `/health` check with the manifest showing the OpenRouter embedding model and 768 dims, and an ask and retrieval check on known questions. Applicable decision: the human architecture decision on this PR head.

## Implementation note (issue #55)

Structured output is requested with `response_format` `json_object` and the JSON Schema is added to the prompt, instead of strict `json_schema`: the answer schema has optional fields and a dynamic `status` enum, which strict mode does not accept portably, and all three probed free models returned valid JSON in `json_object` mode. The reply is validated against the schema by the existing check either way, so the fallback behaviour is unchanged.
