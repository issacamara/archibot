# ADR-002: Grounded answers with in-memory retrieval

## Identity and status

- ID: ADR-002-grounded-answers-in-memory-retrieval
- Owner: sf-architect-agent (author); decision: repository owner at the architecture gate
- Status: Accepted
- Decided by owner in chat, 2026-12-01 (relayed to the architect): printed page labels; edition named at upload; remaining choices proposed by the architect and accepted with the architecture gate
- Architecture gate: the human decision on the PR head, recorded on the architecture PR, applies to the whole set
- Related: [SAD](../sad-archibot.md), BRD PR #2, UX PR #3, architecture PR #4, BR-001 to BR-005, BR-007, BR-013, BR-014, ADR-007

## Context

Approved inputs: BRD head `2279e1a76d9865d63e6d0b399831ed41c72191be`, UX head `23941092783f85e1b4f32ed6db7dcdf6f9842b73`, target gcp with Terraform.

Answers must come only from the owner's PDF with chapter, section heading and page (BR-002, BR-007), never present unstated advice as DAMA guidance (BR-013), separate supported from open (BR-005) and allow one clarification in Scenario mode (BR-004). The corpus is one book of roughly 600 pages, about 3000 chunks. The owner chose printed page labels for citations and names the edition at upload (BR-014). Which models answer is decided in ADR-007 (free Gemini API, primary and fallback, one embedding model).

## Decision

- Ingest: pypdf reads the outline (chapter, section) and the PDF's printed page labels; a PDF without page labels fails ingest with a clear message rather than citing physical page numbers. Text is chunked within sections (about 500 tokens, small overlap), embedded with the single embedding model (ADR-007), and written as a versioned index to the private corpus bucket with a manifest (edition and printing named by the owner, PDF sha256, embedding model).
- Serve: the API loads the current index into memory at startup and does cosine top-k (k about 8) in numpy. The model receives only the retrieved passages and returns structured JSON: status, answer, supported/open/no_rule, not_from_book, and cited chunk IDs. The response schema is built per request so `clarify` is offered only on the first Scenario call; the same schema is sent to the primary and the fallback model.
- The server, not the model, builds citations: only retrieved chunk IDs are accepted and mapped to index metadata; an answer with no valid ID becomes `no_passage`. This holds whichever model answered.

## Alternatives and consequences

- Vertex AI Vector Search: always-on endpoint cost for 3000 vectors. Rejected.
- Cloud SQL or AlloyDB with pgvector: always-on instance and a schema for a read-only index. Rejected.
- Whole book in a long-context prompt: higher cost per question and page-level citation is less reliable. Rejected; kept as a fallback if retrieval fails the trial.
- Keyword (BM25) hybrid retrieval: not added now; first tuning lever if the trial shows retrieval misses.
- Consequences: index about 10 to 20 MB in memory; a new index needs a new revision. Answer quality is proven only by the owner trial (BR-010). Citations depend on the PDF having correct printed page labels.

## Verification and approval

Verified as listed in the SAD test strategy. Applicable decision: the human architecture decision on the architecture PR head.
