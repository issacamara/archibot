# ADR-001: Cloud Run single service with FastAPI and React

## Identity and status

- ID: ADR-001-cloud-run-single-service
- Owner: sf-architect-agent (author); decision: repository owner at the architecture gate
- Status: Accepted
- Decided by owner in chat, 2026-12-01 (relayed to the architect): FastAPI (Python 3.12) backend and React frontend; remaining choices proposed by the architect and accepted with the architecture gate
- Architecture gate: the human decision on the PR head, recorded on the architecture PR, applies to the whole set
- Related: [SAD](../sad-archibot.md), BRD PR #2, UX PR #3, architecture PR #4, BR-008, BR-011, BR-016, UX-001 to UX-020

## Context

Approved inputs: BRD head `2279e1a76d9865d63e6d0b399831ed41c72191be`, UX head `23941092783f85e1b4f32ed6db7dcdf6f9842b73`, target gcp with Terraform.

One owner, a few sessions a week, best effort availability (BR-008, BR-016), no spending cap but cost reported (BR-011). The UI must port the approved prototype (`docs/ux/prototype-archibot.html`) and meet UX-001 to UX-020. The ingest step needs PDF parsing and embeddings; the answer path needs a model client and Firestore. The owner stated: "Use FastAPI for the backend" and "For the WebUI/frontend, use React."

## Decision

- Backend (owner-confirmed): one Python 3.12 FastAPI application, uvicorn, dependencies locked with `uv`.
- Frontend (owner-confirmed React): a React single-page app in `web/`, written in TypeScript (strict), built with Vite. The factory templates name no frontend build tool, so Vite is used: it is the standard React build tool without a framework and emits plain static assets. TypeScript is recommended and adopted because the API types are generated from `contracts/openapi.yaml` and the answer states are a tagged union the compiler can check. No SSR, no Next.js: one user, behind sign-in, no SEO or first-paint requirement. No router, state or UI library: two routes, a few components, prototype CSS tokens ported as CSS variables.
- Serving: one container. A multi-stage Dockerfile builds the UI with Node in the first stage (`npm ci && npm run build`) and copies `web/dist` into the Python runtime image; FastAPI serves hashed assets with `StaticFiles` and `index.html` for `/` and `/saved`. Same origin removes CORS and lets one IAP policy cover UI and API (ADR-004). The runtime image has no Node.
- Runtime: Cloud Run service with min 0 and max 1 instance; the same image runs the ingest step as a Cloud Run job.
- Checks added for the UI: ESLint (typescript-eslint, react-hooks, jsx-a11y, `react/no-danger`), Prettier, `tsc --noEmit`, Vitest + Testing Library, Vite build, `npm audit --audit-level=high`.

## Alternatives and consequences

- Vanilla JS port of the prototype (previous proposal): no build step, but replaced by the owner's React decision.
- Static hosting (GCS/Firebase Hosting) for the React build plus a separate API: two deploy targets, CORS, and a second access-control setup. Rejected.
- Next.js or other SSR: a Node runtime and server rendering for no requirement. Rejected.
- Plain JavaScript React: workable, but loses compile-time checks of the contract types. Rejected.
- GKE or a VM: always-on cost and operations for one user. Rejected. App Engine standard: workable, but Cloud Run has better Terraform support and the same image runs the job. Rejected.
- Consequences: a Node toolchain and npm dependency surface in the build (scanned, locked, Node not in runtime); cold starts of a few seconds after idle (inside the 2 minute budget, BR-010); max 1 instance doubles as a spend limit; UI and API always ship and roll back together.

## Verification and approval

Verified as listed in the SAD test strategy. Applicable decision: the human architecture decision on the architecture PR head.
