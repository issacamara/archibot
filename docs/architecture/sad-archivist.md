# SAD: Archivist

## Identity

- Artifact ID: SAD-archivist (version recorded by PR head SHA; this file carries no approval status)
- Owner: sf-architect-agent (author); human architecture gate: repository owner
- Status: Draft for architecture review (the decision lives in the PR decision record)
- Purpose: Implementable design, contracts, risk-based verification and GCP deployment (Terraform) for the approved Archivist BRD and UX specification

## Sources

- Approved BRD `docs/requirements/brd-archivist.md` (BR-001 to BR-016): PR #2, approved head `2279e1a76d9865d63e6d0b399831ed41c72191be`, merge `e252ab1be9bf5791e9cde012a5a8cc9b642f7b8a`. Business decision carries forward RK-A, PDF edition, cost ceiling and TOGAF timing.
- Approved UX `docs/ux/ux-archivist.md` (UX-001 to UX-020), journey and state `.puml` sources and `docs/ux/prototype-archivist.html`: PR #3, approved head `23941092783f85e1b4f32ed6db7dcdf6f9842b73`, merge `ac479d14d9361aee1f0cdeda1becdfaea3beef1b` (this phase's base). The UX decision approved the open questions with their defaults: Trial sheet kept outside the app (UX-019 not applicable), citation read-only, no cancel while loading, no dark-mode requirement beyond the prototype.
- Owner answers to this phase's open questions (2026-12-01, relayed from the owner's chat answers; recorded in the PR): Google sign-in through IAP limited to the owner's account; citations use printed page labels, edition named by the owner at upload; Firestore PITR off in production; Vertex AI data caching off (not applicable now that no Vertex AI is used); region `europe-west1`; real book in dev; budget alert at 5 EUR per month; free Gemini API for the primary and fallback models and for embeddings (owner uses the app from the EEA and accepts the paid-only clause risk, see ADR-007); project IDs `dev-archibot` and `prod-archibot`; FastAPI (Python 3.12) for the backend; React for the web UI.
- Verified facts relayed by the coordinating agent (2026-12-01): Cloud Run IAP documentation (`run/docs/securing/identity-aware-proxy-cloud-run`, `iap/docs/custom-oauth-configuration`) and the Gemini API terms (`aistudio.google.com/docs/terms`, effective 2026-03-23); details in ADR-004 and ADR-007.
- Target: `gcp` for development and production (`.factory.json`), Terraform mandatory. Factory revision `a0b00b49b3438a60741c8563c424a0982c2e6a67`.
- Existing capabilities: `origin/development` holds documents only (no code, CI or Terraform). The factory workflows (`repository-checks`, `issue-labels`, `cleanup-merged-branch`) and `scripts/check_gate.py` arrive with PR #1 (open). The UX prototype is plain HTML/CSS/JS; its markup, CSS tokens, wording and states are ported into React components.
- Skills used and their revisions: listed in the PR body (factory skills at the factory SHA; installed `google-cicd-terraform`, `cloud-run-basics` and `archify` with content hashes).

## Related records

- Phase PR: #4. Prior phases: PR #2 (business), PR #3 (UX/UI).
- ADRs: [ADR-001](adr/ADR-001-cloud-run-single-service.md), [ADR-002](adr/ADR-002-grounded-answers-in-memory-retrieval.md), [ADR-003](adr/ADR-003-firestore-saved-entries.md), [ADR-004](adr/ADR-004-access-by-iap.md), [ADR-005](adr/ADR-005-terraform-projects-state-and-identity.md), [ADR-006](adr/ADR-006-digest-promotion-verify-before-traffic.md), [ADR-007](adr/ADR-007-free-gemini-api-primary-and-fallback.md), [ADR-008](adr/ADR-008-openrouter-free-models.md), [ADR-009](adr/ADR-009-service-env-rolled-by-deploy.md), [ADR-010](adr/ADR-010-paid-openrouter-embedding-model.md), [ADR-012 (bootstrap)](adr/ADR-012-bootstrap-apply-from-github-actions.md) ([design](bootstrap-apply-design.md)).
- Contract: [contracts/openapi.yaml](contracts/openapi.yaml).
- Models: [component](component-archivist.puml), [class](class-archivist.puml), [sequence](sequence-archivist-ask-and-save.puml), [deployment](deployment-archivist.puml). Archify visual (one for this phase) of the deployment model: [deployment-archivist.archify.html](deployment-archivist.archify.html) with its JSON and receipts alongside.

## Approved context and scope

One owner asks study questions and practical scenarios about their own DAMA-DMBOK2 2nd ed. PDF and gets answers grounded only in that book with chapter, section heading and printed page (BR-001 to BR-007, BR-013). Selected answers are saved, edited and deleted (BR-006). Light use: a few sessions a week, under 200 saved entries after a year, best effort availability (BR-008, BR-016). No sharing, export, phone or offline (BR-008, UX-001). Access is a Google sign-in through IAP limited to the owner's account (owner answer, closes RK-A; see BR-015 below). The acceptance gate is the owner-run trial (BR-010), held outside the app.

BR-015 note (supersession, citable in the merge decision): **The owner's IAP decision (ADR-004, 2026-12-01) supersedes the BRD text "private link, no sign-in" in BR-015, AC-019, A16 and RK-A, and satisfies AC-019 by making the decision (AC-019 asks for the owner decision at Architecture).** The approved BRD file is not edited; this SAD and ADR-004 are the record. The BRD recorded "private link, no sign-in" with the instruction to revisit at Architecture. The owner has now chosen Google sign-in. The app itself still has no sign-in, account or user-switching screen (UX-001); the Google sign-in page is shown by IAP before the app loads. AC-019 is satisfied by recording this decision and the closed RK-A exposure.

Out of scope for this design: multi-source corpora (TOGAF is a later change that repeats the trial, BR-010/AC-018), an in-app trial sheet (UX-019), conversation history, uptime targets (AC-020), multi-user identity, server-side rendering.

## Boundaries, stack and contracts

### Components

| Component | Responsibility | Requirements |
| --- | --- | --- |
| IAP (native on Cloud Run, custom OAuth client) | Google sign-in; only the owner's account (and the CI smoke principal) may reach the service | BR-008, BR-015, RK-A |
| Web UI (`web/`) | React + TypeScript single-page app built with Vite, porting the approved prototype: Ask (Study/Scenario, forms), answer panel states, Saved answers (list, inline edit, delete dialog), routes `/` and `/saved`. All model and entry text rendered as React text nodes; `dangerouslySetInnerHTML` banned by lint. Built assets are served by the API container. | UX-001 to UX-018, UX-020 |
| API (`archivist.api`) | FastAPI app. Checks the IAP identity header against the allowed principals, validates requests, reserves a shared Firestore usage counter slot per model attempt (daily cap, UTC), serves the routes in the contract, and serves the built Web UI (`StaticFiles` for assets, `index.html` for `/` and `/saved`). No server-side session state. | BR-006, BR-008 |
| Model client (`archivist.models`) | Calls the free Gemini API: the primary generation model, then the fallback generation model on quota, rate-limit, 5xx or timeout; one embedding model for index and queries; returns `busy` when both generation models (or the embedding model) are unavailable (ADR-007) | ADR-007, BR-011 |
| Answer service (`archivist.answer`) | Embeds the question, retrieves top passages from the in-memory index, generates with a per-request response schema, validates citations against retrieved chunk IDs and maps the result to an answer status. | BR-001 to BR-005, BR-007, BR-013 |
| Index (`archivist.index`) | Loads the current index (chunks with chapter, section, printed page labels, embeddings and the embedding provenance) from the corpus bucket at startup; cosine top-k in numpy. | BR-002, BR-014 |
| Entries store (`archivist.entries`) | Firestore create, list newest first, update question/answer, hard delete. Citation is immutable after save. | BR-006, UX-015 to UX-018 |
| Ingest job (`archivist.ingest`) | Admin process in the same image, run as a Cloud Run job: reads the PDF and the edition named by the owner, takes chapter and section from the PDF outline and printed page labels from the PDF, chunks by section, embeds with the single embedding model (pausing and resuming within free-tier rate limits), writes a versioned index and moves the `current` pointer. | BR-002, BR-012, BR-014 |

No other components. Each Python module is a plain function set; the only interface seams are the model client and entries store, which tests replace with fakes (design-patterns skill: a test fake and two generation models are the real pressures; no factory, strategy or repository hierarchy). The React app uses plain components, hooks and `fetch`; no router, state-management or CSS framework library (two routes via `history.pushState`, prototype CSS tokens ported as CSS variables).

### Stack (ADR-001, ADR-002, ADR-003, ADR-007)

- Backend (owner-confirmed): Python 3.12, FastAPI, uvicorn; `google-genai` (Gemini API client), `google-cloud-firestore`, `google-cloud-storage`, `pypdf` (BSD), `numpy`. Locked with `uv` (`uv.lock`, hashes).
- Frontend (owner-confirmed React): React, TypeScript (strict), Vite; ESLint (typescript-eslint, react-hooks, jsx-a11y); Vitest + Testing Library. Locked with `package-lock.json` (`npm ci`). No SSR, no Next.js.
- Models (all free-tier Gemini API): a Flash-class primary generation model, a Flash-Lite-class fallback generation model, and one embedding model (`gemini-embedding-001` is in the free tier). Model IDs are Terraform variables (`primary_model_id`, `fallback_model_id`, `embedding_model_id`) recorded in deployment evidence; changing the embedding model requires re-ingest. A switch to paid service is configuration only (ADR-007).
- One container image on Cloud Run (service and ingest job) with native IAP, Firestore Native for saved entries, Cloud Storage for the PDF and index, Secret Manager for the Gemini API key, Artifact Registry for images.
- Image build (multi-stage Dockerfile): stage 1 `node` (LTS, pinned by digest) runs `npm ci && npm run build` in `web/` to produce `web/dist`; stage 2 `python:3.12-slim` (pinned by digest) runs `uv sync --frozen --no-dev` and copies `web/dist` to the app's static directory. The runtime image contains no Node toolchain.
- Tests: pytest, FastAPI TestClient, Firestore emulator; Vitest + Testing Library; Playwright (Python) with axe-core for end-to-end UI and accessibility.

### Interfaces

Contract file: [contracts/openapi.yaml](contracts/openapi.yaml) (frozen at approval; changes go through architecture). The React client's request and response types are generated from it (`openapi-typescript`, dev dependency) so the UI and API cannot drift silently. Every route sits behind IAP; requests without an IAP identity never reach the app. Summary:

| Method and path | Purpose | Success | Failures |
| --- | --- | --- | --- |
| `GET /health` | Readiness; 200 only when the index is loaded (Cloud Run probes call it inside the container, not through IAP) | 200 `{status, index_version, build}` | 503 index not loaded |
| `POST /api/ask` | Answer a question; stores nothing | 200 `AskResult` | 400 validation, 401/403 identity, 429 daily cap (shared UTC counters, `Retry-After`), 422 invalid `answer_model`, 503 `busy` (both free models unavailable, with `Retry-After`) or `not_ready` |
| `GET /api/entries` | Saved entries, newest first | 200 list | 401/403 |
| `POST /api/entries` | Save `{question, answer, citation_ids}`; server resolves citations from the index | 201 entry | 400 (empty fields or unknown citation ID), 401/403 |
| `PATCH /api/entries/{id}` | Edit question and/or answer; citation is not accepted | 200 entry | 400 empty value, 401/403, 404 |
| `DELETE /api/entries/{id}` | Permanent delete | 204 | 401/403, 404 |
| `GET /`, `/saved`, `/assets/*` | Built React app (`index.html` for the two routes, hashed assets) | 200 | IAP sign-in redirect |

`AskResult.status` is one of `answered_full`, `answered_partial`, `out_of_scope`, `no_passage`, `clarify`, each mapping to one UX answer panel state (UX-007, UX-010 to UX-014). `answered_*` always carries at least one citation; out-of-scope and no-passage carry no answer, citation or save option (UX-011). `AskResult.model` (`primary` or `fallback`) is returned for trial evidence and not shown as answer content. Errors use `{error: <code>, message}`; the UI maps `busy` to the Error state with the text "The assistant is busy. Try again in a few minutes." and Retry, and other 5xx and network failures to the Error state with Retry (UX-014), keeping the question in both cases.

Request limits: question up to 2000 characters, clarification reply up to 1000, entry answer up to 20000; blank after trim is rejected (UX-004, UX-016).

### Failure contracts in the answer service

- Citations are never produced by the model as text. Whichever model answers returns chunk IDs in the same response schema; the server keeps only IDs that were in the retrieved set and builds the citation line (chapter, section heading, printed page label or range) from index metadata. An `answered_*` result with no valid ID becomes `no_passage` (BR-002, AC-002, UX-006). The rule does not depend on the model, and the contract tests run it for the primary and fallback fakes.
- The response schema is built per request: `clarify` is offered only in Scenario mode when no clarification was given yet, so a second clarification cannot be returned by either model (BR-004, UX-012).
- Content the model marks as not stated by the book is returned in `not_from_book` and is never attached to a citation (BR-013, UX-013).
- Partial answers return `supported`, `open` and `no_rule` (BR-005, UX-007).
- Timeouts: primary model 20 s, fallback model 30 s; Cloud Run request timeout 90 s. A malformed structured response counts as a failure and goes to the fallback. Fallback rules are in ADR-007; no other retry; the UI Retry resubmits (UX-014).

## Data and security

### Data lifecycle

| Data | Where | Created | Retained | Deleted |
| --- | --- | --- | --- | --- |
| Book PDF | `gs://<project>-corpus/source/` (private), both environments | Owner uploads and names the edition and printing (BR-014) after the BR-012 statement (recorded A2) | Until the owner deletes it | Owner deletes object; versioning keeps noncurrent copies 30 days |
| Index | `gs://<project>-corpus/index/<pdf-sha256>-<utc>/` + `index/current` pointer; manifest records edition, PDF sha256 and embedding model | Ingest job | Last 3 versions (lifecycle rule) | Older versions by lifecycle |
| Saved entry | Firestore `entries/{id}`: question, answer, citation list (chapter, section, page, chunk IDs), created_at, updated_at | Save (UX-008) | Until the owner deletes (no expiry, UX-018) | Hard delete (UX-017); final, no PITR |
| Question, answer not saved | Request memory only in the app; React state only in the browser (no localStorage) | Ask | Not stored or logged by the app; see provider note | Ends with the request and page (AC-008, UX-009) |
| Gemini API key | Secret Manager `gemini-api-key` in each project | Owner adds a version | Latest enabled version | Rotation disables the old version |
| IAP OAuth client secret | Secret Manager `iap-oauth-client-secret` in each project | Owner adds a version after creating the client | Latest enabled version | Rotate in the console, add a version, re-apply |
| Logs | Cloud Logging `_Default` (30 days) | Request metadata, status, model used, latency, token counts | 30 days | Automatic |

Logging rule: the app never logs request or response bodies, questions, answers or keys.

Deletion and recovery: point-in-time recovery is off in both environments, so a deleted entry is gone immediately and permanently (owner answer). There is no scheduled export. The only recovery for saved entries is a manual `gcloud firestore export` the owner may take before a risky change; without one, lost entries cannot be restored. Database delete protection and the Terraform destroy guard stay on so infrastructure changes cannot remove the database.

### Privacy and provider data use (ADR-007)

- Questions and retrieved book passages are sent to the Gemini API free tier (covered by the A2 owner statement on sending passages to an external model).
- The owner uses the app from the EEA. Under the Gemini API terms (effective 2026-03-23), for users in the EEA, Switzerland or the UK the paid-service data-use terms apply to unpaid quota as well, so Google does not use this content to improve its products. The earlier owner acceptance of free-tier data use for product improvement is therefore not needed in practice; it is kept on record.
- The same terms say only Paid Services may be used when making API clients available to users in the EEA, Switzerland or the UK. The owner accepted this grey-zone risk for personal, single-user use (ADR-007, T13). If Google enforces the clause, the fix is a configuration switch to paid service.
- No Vertex AI is used, so the Vertex data-caching setting does not apply. If the owner ever switches `model_backend` to `vertex`, caching is turned off at that time (owner answer stands).
- AC-008 and UX-009 cover the app's own storage; any provider-side processing under the Gemini API terms is outside the app.

### Identity and access (ADR-004)

- IAP, native on Cloud Run (no load balancer): the service has `iap_enabled = true`; `roles/iap.httpsResourceAccessor` is granted with `google_iap_web_cloud_run_service_iam_member` to `user:${var.owner_email}` (Terraform variable, never hard-coded) and to the CI deployer service account for the smoke test; `roles/run.invoker` is granted only to the IAP service agent `service-<PROJECT_NUMBER>@gcp-sa-iap.iam.gserviceaccount.com`. No `allUsers` binding. Native IAP works for projects with no organisation and a personal @gmail.com account (Cloud Run IAP documentation, checked 2026-12-01), so no load balancer is needed; IAP cannot be enabled on both a load balancer and the service at once.
- The app checks `X-Goog-Authenticated-User-Email` against `ALLOWED_PRINCIPALS` (owner email and deployer SA, from Terraform) and returns 403 otherwise. Only IAP can invoke the service, so the header cannot come from anyone else; the check guards against an IAM misconfiguration.
- OAuth client: Google-managed OAuth clients serve only internal users of an organisation, so this personal-account, no-organisation setup needs a custom OAuth client and an External OAuth consent screen. Terraform cannot create the client in a no-organisation project, so the owner creates the consent screen (External, with the owner as test user or published) and the client once per project in the console ("Auto generate credentials" is acceptable). The owner holds `roles/iap.settingsAdmin` and `roles/oauthconfig.editor` for this. The client secret is stored in Secret Manager (`iap-oauth-client-secret`); Terraform's `google_iap_settings` sets `oauth_client_id` and the secret, using a write-only or ephemeral argument if the provider offers one for that field (checked at implementation). Otherwise the secret ends up in Terraform state, protected by the private state bucket (T12).
- Workloads use service accounts, no keys: runtime SA (Firestore user, corpus read, read of `gemini-api-key`), ingest SA (corpus write, read of `gemini-api-key`). CI uses Workload Identity Federation (ADR-005).

### Threat model (factory-threat-modeling)

Assets: saved entries (confidentiality, integrity), book text (licensed content), Gemini API key, IAP OAuth client secret, GCP spend, deployment pipeline and Terraform state. Trust boundaries: browser to IAP and Cloud Run (public internet), Cloud Run to Gemini API (API key over the internet), Cloud Run to Firestore/GCS (Google IAM), GitHub Actions to GCP (OIDC federation), owner workstation to GCP (owner IAM). Likelihood and impact are qualitative for a single-user personal tool with low failure cost (A13).

| # | Scenario | Boundary | Impact | Likelihood | Mitigation and verification | Residual |
| --- | --- | --- | --- | --- | --- | --- |
| T1 | Someone other than the owner reaches the app | Internet to IAP | Medium | Very low | IAP with only the owner and the deployer SA as accessors; invoker only the IAP service agent; app principal check. Test: unauthenticated request gets the IAP redirect; another Google account gets 403; `get-iam-policy` shows no `allUsers` | Owner Google account compromise |
| T2 | Deployer SA used to read or change entries | GitHub to GCP | Medium | Low | WIF bound to one branch ref; smoke test only reads and asks; actions pinned by SHA | The SA has app access so the smoke test can run (accepted) |
| T3 | Prompt injection in the question makes the model ignore grounding or invent citations | Browser to model | Medium (misleading advice, BR-013) | Medium | Citations resolved server-side from retrieved IDs only, for both models; structured output; out-of-book content labelled; owner verifies every answer (rubric). Test: fake model returns unknown IDs and is rejected, for the primary and fallback fakes; trial probes | Model may still paraphrase wrongly; caught by owner verification (BR-010) |
| T4 | Stored or model text renders as script (XSS) | Browser | Medium | Low | React text rendering; `dangerouslySetInnerHTML` banned by ESLint (`react/no-danger`); CSP `default-src 'self'; frame-ancestors 'none'` (Vite output has no inline script). Test: entry containing `<script>` renders as text (Vitest and Playwright) | Low |
| T5 | Cross-site request changes entries (CSRF) through the IAP session | Browser | Medium | Low | API accepts only `application/json` and rejects a foreign `Origin`. Test: form-encoded and cross-origin POST rejected | Low |
| T6 | Corpus bucket or state bucket made public | GCP | High (licensed text, state) | Low | Uniform access, public access prevention enforced in Terraform; trivy config scan in CI | Low |
| T7 | Stolen CI credentials deploy or change infrastructure | GitHub to GCP | High | Low | No SA keys; WIF provider conditions bind dev deployer to `refs/heads/development`, prod deployer to `refs/heads/main`, planner read-only; exact-head human gates | Deployer SA is powerful inside its project (needed for Terraform) |
| T8 | Dependency or image compromise (Python or npm) | Build | High | Low | `uv.lock` with hashes and `package-lock.json` with `npm ci`; pip-audit, `npm audit --audit-level=high`, trivy image scan; base images pinned by digest; Dependabot for pip, npm and actions; Node only in the build stage | Low |
| T9 | Spend growth or free quota exhaustion (loops, retries) | Cloud Run, Gemini API | Low (A13, BR-016) | Low | No paid model in the path (except OpenRouter embeddings, ADR-010: cents, capped by an OpenRouter key credit limit); IAP stops outside callers; max instances 1, concurrency 8, daily ask cap; budget alert at 5 EUR per month; quota exhaustion gives `busy`, not cost | Budget alerts but does not cap (BR-011); `busy` periods possible |
| T10 | Book passages and questions used by the provider to improve products | Cloud Run to Gemini API | Medium (licensed text, owner questions) | Low | For EEA users the paid data-use terms apply to unpaid quota (no use to improve products); BR-009 rule for inputs; the owner had also accepted free-tier data use | Depends on Google's terms and the owner's location staying in the EEA |
| T11 | Gemini API key leaks and is abused | Secret Manager, logs | Low (free-tier quota only; unbilled project) | Low | Key in Secret Manager, never logged or sent to the browser; key restricted to the Generative Language API in an unbilled project; rotation by new secret version | Low |
| T12 | Secret values in Terraform state | Terraform | High | Low | Terraform creates secret containers only; the Gemini key and OAuth client secret are added by the owner; the OAuth secret reaches IAP settings through a write-only argument where available; state bucket private, versioned, access limited to owner, deployer and planner | The OAuth client secret may sit in state if no write-only argument exists |
| T13 | Google enforces the EEA paid-only clause (API calls refused or account action) | Cloud Run to Gemini API | Medium (app unusable until switched) | Unknown | Owner accepted the grey-zone risk for personal single-user use; switching to paid is configuration only (`gemini-api-key` from a billed project, or `model_backend = vertex` plus re-ingest); budget alert covers the then-paid spend | Accepted by the owner |

### Twelve-factor assessment (factory-twelve-factor-app)

| Factor | Decision |
| --- | --- |
| Codebase, dependencies | One repo, one image; `uv.lock` and `package-lock.json` |
| Config | Environment variables from Terraform; Gemini API key from Secret Manager; no config in code; the React build has no environment-specific config (same-origin API) |
| Backing services | Firestore, GCS, Gemini API addressed by env config |
| Build, release, run | Image (with built UI) built once per development commit, identified by digest, promoted unchanged to production (ADR-006) |
| Processes | Stateless; index is a read-only cache loaded at start; the daily call counters live in Firestore (`usage_counters/<UTC day>`, shared with the evaluation worker); the only in-memory state is the per-model backoff flags (safe to lose) |
| Port binding, concurrency | uvicorn on `$PORT`; horizontal scaling not needed (max 1 instance is a cost and cap decision, not a correctness need) |
| Disposability | Startup loads index (target under 10 s), SIGTERM handled by uvicorn |
| Dev/prod parity | Same image, Terraform and real book in two projects; only tfvars differ. Local development: Vite dev server proxies `/api` to uvicorn |
| Logs | JSON to stdout, metadata only |
| Admin processes | Ingest is a Cloud Run job from the same image |

## Document layout note

ADRs live in `docs/architecture/adr/` (`ADR-001-short-title.md` naming, as the operating guide requires). The README's layout hint names `docs/architecture/decisions`; the operating guide and templates do not require that folder, so the hint is treated as a suggestion and `adr/` is kept. Contracts are in `docs/architecture/contracts/`; diagrams sit beside the SAD in `docs/architecture/` (not a `diagrams/` subfolder) so each `.puml` and its Archify outputs share one directory as the operating guide requires. Reconciling the README hint is a follow-up for the factory owner, not changed here.

## Architecture models

- Component: [component-archivist.puml](component-archivist.puml) (ADR-001, ADR-002, ADR-003, ADR-004, ADR-007)
- Class (domain and contract types): [class-archivist.puml](class-archivist.puml) (ADR-002, ADR-003, ADR-007)
- Sequence (IAP access, ask with one clarification and model fallback, save, edit, delete): [sequence-archivist-ask-and-save.puml](sequence-archivist-ask-and-save.puml) (ADR-002, ADR-004, ADR-007)
- Deployment (two projects, IAP, CI, Terraform state, budget): [deployment-archivist.puml](deployment-archivist.puml) (ADR-004, ADR-005, ADR-006), with the phase's Archify visual [deployment-archivist.archify.html](deployment-archivist.archify.html)

PlantUML is not installed here, so the sources were not rendered; this is recorded in the PR.

## Non-functional requirements

| NFR | Target | Source | Verification |
| --- | --- | --- | --- |
| Answer latency | Warm ask p95 under 20 s; cold start adds under 10 s; a primary-model failure adds at most 20 s before fallback; leaves the owner about 60 s of the 2 min budget for checking in the worst case | BR-010, AC-012 | Timed in dev smoke and the trial |
| Citation validity | 100 percent of shown answers carry a resolvable chapter, section and printed page | BR-002, AC-002, UX-006 | Unit tests on resolution for both models; owner check in trial |
| Grounding | Only book passages used; out-of-book content labelled | BR-007, BR-013, AC-005, AC-009 | Contract tests with fake models; trial probes |
| Retention | Only saved entries persist in the app; no question or answer in logs or browser storage | BR-006, AC-008, UX-009 | Emulator test counts documents; log-capture test; Playwright checks storage is empty |
| Access | Only the owner's Google account | BR-008, BR-015 | IAP checks in dev and prod |
| Accessibility | WCAG 2.2 AA; no serious axe violations | UX-020 | jsx-a11y lint; Playwright + axe in CI; manual keyboard pass |
| UI weight | Initial JS bundle under 200 KB gzip (React plus app; no UI library) | BR-008 (computer with internet), UX-010 | Vite build report in CI |
| Availability | Best effort, no SLA, no uptime check | BR-016, AC-020 | Absence of uptime check and SLA |
| Cost | Scale to zero for the app (the evaluation worker is configured min 0 but is kept warm by its 5-minute reconciliation once a run was dispatched; per-request billing keeps its cost low); no paid model calls in the Gemini path (free Gemini API only); with `model_backend = "openrouter"` embeddings use a paid model (ADR-010: under 1 cent per ingest, bounded by an OpenRouter key credit limit set by the owner, which the GCP budget alert does not see); GCP services within or near free tiers; budget alert at 5 EUR per month; IAP pricing not checked (open question) | BR-011, AC-014 | Billing report after trial; budget alerts |
| Scale | One user, under 200 entries, about 3000 chunks | BR-006, BR-008 | Not load tested (not needed) |
| Security | Threat model mitigations above | BR-015 | CI security jobs and tests listed below |

## Test strategy (factory-test-strategy-design)

Highest risks: wrong or invented citations, answers that go beyond the book, free-quota exhaustion, retention beyond selection, and access exposure. Answer quality itself is only measurable by the owner trial; automated tests prove the contracts around the models with fakes, and the trial proves quality. UI states are tested twice on purpose: Vitest + Testing Library proves each component renders each state from a given API result (fast, many cases), and Playwright proves the real built app against the real FastAPI app with a fake model (fewer, journey-level cases).

| AC / UX | Test | Level | Environment / artifact | Expected evidence |
| --- | --- | --- | --- | --- |
| AC-002, AC-016, UX-006 | Citation resolution keeps only retrieved IDs; `answered_*` without valid ID becomes `no_passage`; citation line format; run with the primary and fallback model fakes | Unit (pytest) | CI, fake models | pytest results |
| ADR-007 | Primary to fallback on 429, quota, 5xx, timeout and malformed output; no fallback on 400; backoff skips an exhausted model until reset; both unavailable gives 503 `busy` with `Retry-After`; embedding failure gives `busy` (no second embedding model); ingest refuses an index whose manifest model differs from `embedding_model_id` | Unit (pytest) | CI, fake models | pytest results |
| AC-016, BR-014 | Ingest of a generated fictional PDF with outline and printed page labels yields correct chapter, section, page per chunk; a PDF without page labels fails ingest with a clear message | Integration | CI fixture PDF (fictional text, BR-009) | pytest results |
| AC-003, UX-005 | Each Study form sends its form value and renders the result | Unit (pytest, Vitest) + E2E | CI, fake model | pytest, Vitest, Playwright |
| AC-004, AC-005, UX-012 | `clarify` offered only on first Scenario call; second call schema excludes it; UI shows one clarification then no more | Unit (pytest, Vitest) + E2E | CI, fake model | pytest, Vitest, Playwright |
| AC-006, UX-007, UX-013 | Partial result renders supported, open and no-rule line; `not_from_book` in its labelled block without citation | Component (Vitest) + E2E | CI | Vitest, Playwright |
| AC-009, UX-011 | Out-of-scope and no-passage show notice, no answer, citation or Save | Component (Vitest) + E2E | CI, fake model | Vitest, Playwright |
| AC-007, UX-008 | Save stores exactly question, answer, citation; status announced; button becomes "Saved" | Integration + component | Firestore emulator; Vitest | pytest reads stored doc; Vitest |
| AC-008, UX-009 | Ask without save leaves zero documents; no question text in captured logs; reload empties the Ask screen and browser storage holds nothing | Integration + E2E | Emulator, log capture, Playwright | pytest, Playwright |
| AC-017, UX-016, UX-017, UX-018 | Edit refuses empty values and citation changes; delete dialog (Cancel default focus, Escape closes, focus return); delete removes the doc; no TTL | Integration + component + E2E | Emulator, Vitest, Playwright | pytest, Vitest, Playwright, Terraform has no TTL |
| UX-015 | Empty, one and many entries listed newest first | Component + E2E | CI | Vitest, Playwright |
| UX-001, UX-002, AC-010 | No in-app sign-in, share or export controls; examples fictional and fill without submitting | Component + E2E | CI | Vitest, Playwright DOM scan |
| UX-003, UX-004, UX-010, UX-014 | Mode radiogroup keyboard operable; empty question blocked client and server side with inline message and focus return; loading state disables Ask with `aria-busy`; forced `busy` and 500 show the alert and Retry keeps text | Component + E2E + unit | CI | Vitest, Playwright, pytest |
| UX-020 | jsx-a11y lint; axe on each screen and state; keyboard-only ask, save, edit, delete | Static + E2E + manual | CI; manual on dev | ESLint, Playwright report; recorded manual pass |
| BR-015, T1, T5 | Missing or unlisted identity header gets 403; JSON-only and Origin check | Unit | CI | pytest |
| T1 (deployed) | Unauthenticated request redirected to Google sign-in; a second Google account refused; IAM shows no `allUsers` | Manual + scripted | Dev after first deploy | Recorded evidence |
| T4 | Entry with markup renders as text; no `dangerouslySetInnerHTML` | Static + component + E2E | CI | ESLint, Vitest, Playwright |
| Contract drift | Generated TypeScript types from `openapi.yaml` are current (`npm run gen:api && git diff --exit-code`); FastAPI schema matches the contract | Static | CI | Job log |
| Infrastructure | `terraform fmt -check`, `validate`, `tflint`, trivy config; plan reviewed on PR | Static | CI | Job logs, plan comment |
| Deployment | Candidate smoke through IAP with the deployer SA identity: `/` returns the React shell, `/health` 200 with index version, `GET /api/entries` 200, one fixed generic `POST /api/ask` returns a valid status (or `busy`, recorded as a warning, not a failure, since free quota is outside the release) | Smoke | Candidate revision tag URL in each env | Workflow log |
| AC-001, AC-012, AC-013, AC-002, AC-005, AC-006, AC-009 | Owner trial: 10 questions, 5 scenarios, rubric; the model per answer is recorded | Manual | Production (or dev, owner's choice) with the real book index; image digest recorded | Owner scoring sheet (outside the app) |
| AC-014 | Spend reported after trial | Manual | Billing report | Owner record |
| AC-011, BR-009 | Review of every trial input and example question: only generic names and fictional values | Manual | Owner trial inputs (outside the app); fixture PDF and test data in CI reviewed in code review | Owner review record in the trial sheet; PR review of fixtures |
| AC-015, BR-012 | The owner's A2 personal-use statement is on record (BRD A2 and the decision comment) before the real PDF is uploaded or ingested; the ingest runbook step reads "confirm A2 recorded" | Manual (process gate) | Before the first ingest in dev | Owner confirmation recorded in the release or ingest record |
| AC-019 | The IAP decision (ADR-004) is recorded and supersedes the BRD's link-only text | Review | Architecture PR | ADR-004 and this SAD; the architecture decision comment |

Commands (implementation provides them; missing checks keep work incomplete):
- Lint: `uv run ruff check . && uv run ruff format --check .` (includes bandit rules); `npm --prefix web run lint` (ESLint) and `npm --prefix web run format:check` (Prettier).
- Typecheck: `npm --prefix web run typecheck` (`tsc --noEmit`, strict).
- Test: `uv run pytest` (unit, integration with emulator); `npm --prefix web test -- --run` (Vitest); `uv run pytest tests/e2e` (Playwright against the built UI, axe).
- Build: `npm --prefix web ci && npm --prefix web run build`; `docker build .`.
- Security: `uv run pip-audit`; `npm --prefix web audit --audit-level=high`; `trivy image <image>`; `trivy config infra`.
- Terraform: `terraform fmt -check -recursive infra && terraform -chdir=infra/app validate && tflint --chdir infra/app`.

Coverage limits: no automated check of answer truth against the real book (the trial does that); no load test; both models are faked in CI and exercised only in smoke and trial; no cross-browser matrix (Chromium only; the owner uses a desktop browser).

## CI and delivery

GitHub Actions, `permissions: contents: read` by default, `id-token: write` only on jobs that federate to GCP. Actions pinned by commit SHA. Node and Python versions pinned in `web/.nvmrc` and `.python-version`.

| Workflow | Trigger | Jobs (required check names) |
| --- | --- | --- |
| `ci.yml` | `pull_request` to `development`, `epic/**`, `main` | `lint` (ruff, ESLint, Prettier), `typecheck` (tsc), `test` (pytest + emulator, Vitest, Playwright e2e), `build` (Vite build, docker build, image checks including the worker start command and a rejected unauthenticated call), `security` (pip-audit, npm audit, trivy image and config), `terraform` |
| `terraform-plan.yml` | `pull_request` touching `infra/**` | `plan-dev` (and `plan-prod` on PRs into `main`): planner SA, `-lock=false`, plan summary posted to the PR with destroy actions highlighted |
| `deploy-dev.yml` | `push` to `development` | build and push `sha-<commit>` to dev Artifact Registry, `terraform apply` dev, deploy candidate, smoke, shift traffic; job `worker` (#101): worker candidate, private/OIDC-only/command checks, denied calls, shift, coordinated rollback |
| `deploy-prod.yml` | `push` to `main` | resolve the development commit (`HEAD^2` of the promotion merge), copy that digest from dev to prod registry, `terraform apply` prod, deploy candidate, smoke, shift traffic; job `worker` as in dev |
| `repository-checks` (factory) | existing | `workflow-lint`, `tracked-build-output` |

Artifact identity: OCI image digest `sha256:...` built from one development commit (it contains the built UI); the tag `sha-<40-char commit>` is a lookup, the digest is what is deployed. The production promotion PR records the digest. Promotion PRs must use a merge commit so `HEAD^2` is the reviewed development commit; otherwise the workflow fails before deploying.

`.gitignore` for the stack (added by implementation): `.venv/`, `__pycache__/`, `.pytest_cache/`, `.ruff_cache/`, `.mypy_cache/`, `dist/`, `*.egg-info/`, `node_modules/`, `web/dist/`, `coverage/`, `*.tsbuildinfo`, `.vite/`, `.terraform/`, `*.tfstate*`, `tfplan`, `*.tfvars` except committed `*.tfvars.example`, `test-results/`, `playwright-report/`, `.archify/`. `uv.lock`, `web/package-lock.json` and `.terraform.lock.hcl` are committed. The factory `tracked-build-output` check must treat `web/dist/` and `node_modules/` as build output.

## Deployment and operations

| Concern | Development | Production |
| --- | --- | --- |
| GCP project | `dev-archibot` (Terraform default; owner creates, links billing) | `prod-archibot` |
| Trigger | Human-approved merge into `development` | Human-approved production PR merged into `main` |
| Corpus | Real book, ingested by the owner | Real book, ingested by the owner |
| Firestore PITR | Off | Off (deleted means gone) |
| Region | `europe-west1` | `europe-west1` |
| Access | IAP: owner account and dev deployer SA | IAP: owner account and prod deployer SA |

Deploy mechanism (ADR-006): Terraform owns the service, job, IAP, IAM and settings; the image is rolled by `gcloud run deploy --image <digest> --no-traffic --tag cand-<short-sha>`. The candidate's tag URL is smoke-tested through IAP with the deployer SA identity (token per the Cloud Run IAP programmatic-access procedure, verified at the first deployment); only on success does traffic move with `gcloud run services update-traffic --to-revisions=<new>=100`, and the ingest job image is updated to the same digest.

Health checks: Cloud Run startup probe and liveness on `/health` inside the container (200 only when the index is loaded). The smoke test is listed in the test strategy.

Failure handling and rollback:
- Smoke fails on the candidate: no traffic moved; workflow fails; the environment remains on the previous revision; the failing revision is left without traffic for diagnosis. A defect follows triage.
- Fault found after traffic moved (API or UI, since both ship in one image): `gcloud run services update-traffic archivist --to-revisions=<previous-revision>=100` (seconds, no rebuild), then a fix or revert PR through the normal gates. In production this rollback is an emergency step recorded in the release record; the follow-up fix uses the hotfix process. Hashed asset names mean a rolled-back revision serves its own matching UI.
- Bad index: move `index/current` back to the previous version and roll a new revision (`gcloud run services update archivist --update-env-vars INDEX_REFRESH=<utc>`); old index versions are retained (last 3).
- Primary model unavailable or out of quota: automatic fallback to the free fallback model (ADR-007); both unavailable gives `busy` and the UI asks the owner to try later; no operator action. Persistent `busy` or a terms enforcement (T13) is fixed by the paid switch in ADR-007.
- IAP misconfiguration locks the owner out: the owner fixes the IAM binding with their own `gcloud` (break-glass) and the fix follows in Terraform.
- Data: saved entries cannot be restored after deletion or loss (PITR off, no scheduled export). The owner may run `gcloud firestore export gs://<project>-corpus/exports/<utc>` before a risky change; that export is the only recovery path.
- Schema migration: none in this design; entries carry `schema_version: 1` so a later change can migrate in place.
- Infrastructure failure: see Terraform recovery.

Evaluation worker (#101): rolled after the API by the `worker` job (no-traffic candidate with the worker command, checks of private ingress, min 0 and max 1 configuration, single OIDC invoker and command, denied calls with no token and with the deployer token, then traffic shift). Any failure rolls the worker back and the API to its previous revision; in dev the image also loses its `verified-<sha>` tag. The reconciliation chain reschedules itself every 5 minutes once started, so the worker is typically warm rather than at zero instances after the first run; this keeps the heartbeat reporting. A stale heartbeat (no successful reconciliation for 20 minutes) alerts the owner by email (the claim that a never-started environment raises none is unverified); recovery steps are in runbook 10.8.

Observation: Cloud Run metrics (request count, 5xx, latency, instance count), logs with the model per ask, and the budget alert in each project; no uptime check or SLA (BR-016, AC-020).

First-deploy bootstrap order (the Cloud Run service needs an image, and Artifact Registry is empty on a new project):
1. Owner bootstrap (`infra/bootstrap`), consent screen and OAuth client, secrets versions (see Terraform prerequisites).
2. First `terraform apply` of `infra/app` with a placeholder image (`us-docker.pkg.dev/cloudrun/container/hello`, set as the initial `image` variable); this creates Artifact Registry, the service (IAP, IAM), the job, Firestore and buckets, and is the only apply that sets an image (later applies ignore image changes).
3. The workflow builds and pushes the image to Artifact Registry.
4. `gcloud run deploy --image <digest> --no-traffic --tag cand-<sha>`, IAP smoke test, then traffic shift. The ingest job image is updated to the same digest, then the owner uploads the PDF and runs the first ingest; `/health` returns 503 until an index exists, so the first revision is shifted after ingest or accepted with a documented 503 smoke exception for the first deploy only.
In production the digest is copied from the dev registry first (ADR-006), so step 3 is a copy.

Re-ingest (new PDF printing or embedding model): owner uploads, runs `gcloud run jobs execute archivist-ingest --region europe-west1 --args=--edition="<edition and printing>" --wait`, checks the job log (chunk count, outline coverage, page-label coverage, embedding model), then rolls a revision. A new source (TOGAF) is a separate architecture change and repeats the trial (AC-018).

## Terraform for cloud (ADR-005)

Layout: `infra/bootstrap/` (once per environment, applied by the owner) and `infra/app/` (both environments, applied by CI). Environment selection by `-backend-config=env/<env>.backend.hcl` and `-var-file=env/<env>.tfvars`. Terraform `>= 1.6`, `hashicorp/google` pinned with `.terraform.lock.hcl` at a version that supports `iap_enabled` on `google_cloud_run_v2_service`.

Variables: `project_id` (defaults `dev-archibot` / `prod-archibot` via the env tfvars), `region` (default `europe-west1`), `owner_email` (no default, never hard-coded), `billing_account_id`, `budget_amount` (default `5`), `budget_currency` (default `EUR`, must equal the billing account currency or the budget is refused), `primary_model_id`, `fallback_model_id`, `embedding_model_id`, `model_backend` (default `gemini_api`; `vertex` only as the paid upgrade path), `iap_oauth_client_id`, `ask_daily_limit` (default 200), and for the evaluation worker (evaluation ADR-012, #101) `evaluation_daily_limit` (150, not above `ask_daily_limit`), `evaluation_lease_ttl_seconds` (600, equals `archivist.engine.LEASE_TTL_S`), `worker_request_timeout_seconds` (540, below the lease), `tasks_retry_min_backoff_seconds` (660, above the lease), `tasks_retry_max_backoff_seconds` (3600) and `heartbeat_stale_minutes` (20).

Managed resources:
- Bootstrap (per project, owner credentials): state bucket `<project>-tfstate` (versioning, uniform access, public access prevention, noncurrent versions kept 30 days for the whole bucket; `bootstrap-plans/` additionally has 1 day rules that delete sooner); Workload Identity pool and GitHub OIDC provider with `attribute_condition` on `assertion.repository == "issacamara/archibot"`; service accounts `deployer` (WIF principal restricted to the env's branch ref) and `planner` (any ref of this repo, read-only); required API enablement; `google_billing_budget` for the project at `budget_amount` `budget_currency` per month with alerts at 50, 90 and 100 percent of actual and 100 percent of forecast spend, sent to billing admins. The budget sits in bootstrap because it needs billing-account permissions the CI deployer does not have. Vertex AI data caching: not applicable while `model_backend = gemini_api` (no Vertex AI calls); if switched to `vertex`, the owner turns caching off then.
- Evaluation worker (`infra/app/worker.tf`, evaluation ADR-012): Cloud Run service `archivist-worker` from the same image (command `uvicorn --factory archivist.worker_app:create_app`, no IAP, `INGRESS_TRAFFIC_INTERNAL_ONLY`, min 0, max 1 (configuration; not idle at zero once reconciling), request timeout 540 s, own service account); `google_cloud_tasks_queue` `archivist-evaluation` (one concurrent dispatch, retry spacing 660 s to 3600 s, 10 attempts); service account `archivist-tasks` as the OIDC identity of every task and the only `roles/run.invoker` member of the worker (no public principal, no IAP agent, no deployer); `roles/cloudtasks.enqueuer` on the queue for the worker and API accounts with resource-level `roles/iam.serviceAccountUser` on the tasks account; `roles/datastore.user` restricted to the default database for the worker and, for the index pin registry, the ingest job; corpus read and model-key secret access for the worker; a log-based metric of 204 answers of `/internal/evaluation-reconcile` and an absence alert policy with an email channel to the owner (stale heartbeat). Timing: request timeout < lease TTL (600 s, not renewed during a provider call) < queue retry spacing, enforced by `terraform_data.worker_timing` preconditions and a repository test, so a result is not lost as `uncertain_attempt`. The API service receives `WORKER_URL`, `TASKS_*` and `EVALUATION_DAILY_LIMIT` in its env.
- App: `google_project_service` set (adds `cloudtasks`, `logging`, `monitoring`); Artifact Registry repo (cleanup keeps 2 recent images to stay in the free tier); corpus bucket (private, versioning, lifecycle); Firestore Native `(default)` database in `europe-west1` with delete protection and PITR disabled; Secret Manager secrets `gemini-api-key` and `iap-oauth-client-secret` (no versions); runtime and ingest service accounts with `google_project_iam_member` and resource-level bindings only (never `google_project_iam_policy`); `google_cloud_run_v2_service` (min 0, max 1, concurrency 8, 1 vCPU, 1 GiB, startup probe, `iap_enabled = true`, `deletion_protection = true`, `ignore_changes` on image, container env, revision name, traffic and client fields; the deploy workflow rolls the env from the `service_runtime` output together with the image, ADR-009); `roles/run.invoker` only for `service-<PROJECT_NUMBER>@gcp-sa-iap.iam.gserviceaccount.com`; `google_iap_settings` with the owner-created OAuth client; `google_iap_web_cloud_run_service_iam_member` granting `roles/iap.httpsResourceAccessor` to `user:${var.owner_email}` and the deployer SA; `google_cloud_run_v2_job` for ingest; in prod, reader on the dev Artifact Registry repo for the prod deployer (digest promotion).

State, access, locking: GCS backend `bucket = <project>-tfstate`, `prefix = app` (or `bootstrap`); GCS native locking; versioned objects for recovery. State access: deployer SA (object admin), planner SA (object viewer, plans with `-lock=false`), owner. No secret values in state.

Credentials: GitHub Actions authenticate with `google-github-actions/auth` via WIF; no SA keys anywhere. The owner uses their own `gcloud` login for bootstrap and break-glass. The Gemini API key is created by the owner in Google AI Studio in a separate project without billing (calls through a billed project count as Paid Service under the Gemini API terms), restricted to the Generative Language API, and stored as a version of `gemini-api-key` in each environment project.

Review and apply: a PR touching `infra/**` gets `fmt`, `validate`, `tflint`, trivy config and a speculative plan posted to the PR; the reviewer checks destroy and IAM changes. The human merge decision approves that head. After merge, `deploy-dev.yml` (or `deploy-prod.yml`) runs `terraform plan -out=tfplan` and `terraform apply tfplan` with the deployer SA; the apply refuses to continue if the plan contains a destroy of the Firestore database, corpus bucket or state bucket (guard step on `terraform show -json`), which then needs an explicit human change.

Infrastructure verification: after apply, `terraform plan -detailed-exitcode` returns 0 (no drift), the service answers through IAP for the deployer SA, an unauthenticated request is redirected to sign-in, and `gcloud run services get-iam-policy` shows only the IAP service agent as invoker.

Recovery: failed apply leaves the lock released by Terraform; a stuck lock is removed with `terraform force-unlock <id>` by the owner after confirming no apply runs. Corrupt state is restored from the previous object version in the state bucket. Deleted protected resources are blocked by `deletion_protection` and the destroy guard. Lost WIF or IAP configuration is re-applied from `infra/bootstrap` or `infra/app` by the owner.

Prerequisites the owner performs (account actions an agent must not take): create `dev-archibot` and `prod-archibot` (or available IDs if taken) and link billing; create the unbilled AI Studio project and Gemini API key; in each project, with `roles/iap.settingsAdmin` and `roles/oauthconfig.editor`, configure an External OAuth consent screen and create the IAP OAuth client ("Auto generate credentials" is acceptable), then add its secret to `iap-oauth-client-secret` and set `iap_oauth_client_id`; run bootstrap with their own credentials (including the budget); add the `gemini-api-key` secret version; upload the PDF and name its edition and printing; run the first ingest in each environment.

## Decisions and approval

| ADR | Decision | Main alternative rejected |
| --- | --- | --- |
| [ADR-001](adr/ADR-001-cloud-run-single-service.md) | One container on Cloud Run: FastAPI (Python 3.12) API serving a React + TypeScript + Vite UI, scale to zero (FastAPI and React owner-confirmed) | Separate static hosting; Next.js/SSR; GKE; App Engine |
| [ADR-002](adr/ADR-002-grounded-answers-in-memory-retrieval.md) | Embeddings with an in-memory index loaded from GCS; structured output; server-side citations | Vertex Vector Search, pgvector, whole-book long context |
| [ADR-003](adr/ADR-003-firestore-saved-entries.md) | Firestore Native for saved entries, PITR off | Cloud SQL, JSON object in GCS |
| [ADR-004](adr/ADR-004-access-by-iap.md) | Google sign-in through native Cloud Run IAP with an owner-created OAuth client, owner account only (owner-confirmed) | Secret link; load balancer with IAP |
| [ADR-005](adr/ADR-005-terraform-projects-state-and-identity.md) | Two projects, GCS state with locking, WIF, bootstrap by owner, budget in bootstrap | One project with prefixes; SA keys |
| [ADR-006](adr/ADR-006-digest-promotion-verify-before-traffic.md) | Build once, promote digest, smoke candidate before traffic, traffic rollback | Rebuild per env; Terraform-managed image; Cloud Deploy |
| [ADR-007](adr/ADR-007-free-gemini-api-primary-and-fallback.md) | Free Gemini API for primary and fallback generation and for embeddings; paid switch is configuration only (owner-confirmed, EEA clause risk accepted) | Paid Vertex AI fallback; paid Gemini API |
| [ADR-008](adr/ADR-008-openrouter-free-models.md) | Proposed (issue #55): `model_backend = "openrouter"` with free OpenRouter models for generation (primary and fallback, structured JSON) and embeddings (768 dims); amends ADR-007; free providers log inputs (owner decision pending) | Paid Gemini key, paid cheap OpenRouter models, Vertex AI |
| [ADR-010](adr/ADR-010-paid-openrouter-embedding-model.md) | Proposed (issue #61): embeddings use the paid OpenRouter model `baai/bge-m3` at 768 dims (config only, one re-ingest) because the free NVIDIA embedding models reject about 15 percent of chunks in content screening; generation stays on free models; amends ADR-008; spend under 1 cent per ingest, bounded by an OpenRouter key credit limit (owner action); retrieval-quality gate with `google/gemini-embedding-001` as fallback model | Free NVIDIA 1B/8B with retry, `thenlper/gte-base`, skipping rejected chunks |

Approval: Pending. The human architecture gate records the decision against the PR head SHA. Downstream orchestration and stack implementation wait for it.

## Open questions

1. IAP pricing (owner): not checked; IAP for Cloud Run is expected to be free or near free at this use, to be confirmed against current pricing before production.
2. BR-014 (owner, at upload): exact edition and printing of the PDF.
3. Recurring cost ceiling after the trial (A9): the 5 EUR budget alert is set now; the owner may change `budget_amount` after the trial. Budget scope: one budget per project (default), so the total alert level across both projects is 10 EUR; say if a single 5 EUR budget across both projects is wanted.
4. Project IDs `dev-archibot` and `prod-archibot` are global; if taken, the owner picks available IDs and sets them in the env tfvars.
5. Free-tier limits (owner, at the trial): the current per-day quotas of the chosen free models decide how often `busy` appears; checked when the model IDs are pinned.
6. Branch protection: on a free private repository the human gates are advisory (operating guide); recorded, not solved here.

Accepted risks recorded here for visibility: the EEA paid-only clause (T13) and the OAuth client secret possibly in Terraform state (T12).
