# ADR-007: Free Gemini API, primary and fallback

## Identity and status

- ID: ADR-007-free-gemini-api-primary-and-fallback
- Owner: sf-architect-agent (author); decision: repository owner at the architecture gate
- Status: Accepted
- Decided by owner in chat, 2026-12-01 (relayed to the architect): free Gemini API for primary and fallback models and embeddings, EEA paid-only clause risk accepted
- Architecture gate: the human decision on the PR head, recorded on the architecture PR, applies to the whole set
- Related: [SAD](../sad-archibot.md), BRD PR #2, UX PR #3, architecture PR #4, BR-002, BR-011, BR-012, ADR-002

## Context

Approved inputs: BRD head `2279e1a76d9865d63e6d0b399831ed41c72191be`, UX head `23941092783f85e1b4f32ed6db7dcdf6f9842b73`, target gcp with Terraform.

The owner wants model use free of charge (BR-011) and uses Archibot from the EEA. The Gemini API terms (`aistudio.google.com/docs/terms`, effective 2026-03-23, checked by the coordinating agent on 2026-12-01) say: "You may use only Paid Services when making API Clients available to users in the European Economic Area, Switzerland, or the United Kingdom." For users there, the paid-service data-use terms also apply to unpaid quota, so Google does not use the content to improve its products. Calls through a billed Cloud project count as Paid Service. The free tier includes `gemini-embedding-001`. The owner decided: "keep free for the primary and fallback models". Retrieval needs index and query embeddings from one model (ADR-002); citations must stay server-built (BR-002).

## Decision

- Generation: two free-tier Gemini API models, a Flash-class primary and a Flash-Lite-class fallback (`primary_model_id`, `fallback_model_id`, Terraform variables). The fallback is used on HTTP 429, quota or resource-exhausted errors, 5xx, timeout (primary 20 s, fallback 30 s) or malformed structured output; never on 4xx validation or safety refusals. After a quota error a model is skipped until its daily reset; after a rate-limit error for 60 s (in-memory flags; max 1 instance).
- Embeddings: one free-tier model (`embedding_model_id`, for example `gemini-embedding-001`) for both the index and queries, so there is one vector space and no cross-provider logic. Ingest pauses and resumes within free rate limits rather than switching models; the index manifest records the model, and the app refuses to serve an index whose model differs from `embedding_model_id`.
- When both generation models, or the embedding model, are unavailable the API returns 503 `busy` with `Retry-After`; the UI shows "The assistant is busy. Try again in a few minutes." with Retry. The daily ask cap (`ask_daily_limit`, default 200) stays as a separate guard.
- Same response schema and the same server-side citation rule for both generation models; `AskResult.model` records which one answered.
- Key: the owner creates the API key in Google AI Studio in a separate project without billing, restricts it to the Generative Language API, and stores it in Secret Manager `gemini-api-key` in each environment project. Never logged or sent to the browser.
- No Vertex AI and no paid model in the answer path. The Vertex data-caching setting is not applicable.

## EEA clause, risk and upgrade path

- The owner accepts the grey-zone risk of using unpaid quota from the EEA for personal, single-user use, against the paid-only clause. This is the owner's decision, not a legal conclusion.
- Data use: under the EEA terms Google does not use the content to improve its products. The owner's earlier acceptance of free-tier data use stays on record but is not relied on.
- Upgrade path if Google enforces the clause, quotas prove too small, or the owner wants to comply strictly; each is configuration, not code:
  1. Paid Gemini API: replace the `gemini-api-key` secret version with a key from a billed project; same models and embeddings, no re-ingest.
  2. Vertex AI: set `model_backend = "vertex"` (Terraform grants the runtime and ingest SAs `roles/aiplatform.user` and enables the API), set Vertex model IDs, turn Vertex data caching off, and re-ingest, because embeddings must come from the same backend as the index.
  The 5 EUR budget alert then covers paid spend.

## Alternatives and consequences

- Paid Vertex AI fallback (previous design): compliant for the fallback path but paid; replaced by the owner's free-only decision.
- Paid Gemini API from the start: compliant with the clause; small cost; not chosen by the owner.
- Consequences: no model spend; `busy` periods when free quotas run out; the app depends on Google continuing the free tier and not enforcing the clause against this use (accepted, SAD T13); latency rises by up to 20 s when the primary fails.

## Verification and approval

Verified as listed in the SAD test strategy (fallback, `busy`, embedding-model check, citation rule for both models). Applicable decision: the human architecture decision on the architecture PR head.
