# Project instructions

Read README.md and .factory.json. Verify the factory revision and its approval record in .factory.json. Read the included docs/operating-guide.md and applicable agent definition before performing a phase. Codex registers each lifecycle role as a project subagent in .codex/config.toml. To invoke one, explicitly ask Codex to delegate the named phase to the matching sf-<phase>-agent role; for example, “Use sf-intake-agent to perform intake for this request.” Project-local Codex settings load only after you trust this project. Claude Code reads this file through CLAUDE.md, exposes each role as a subagent in .claude/agents/, and discovers skills in .claude/skills/. Ask Claude Code to use the named sf-<phase>-agent subagent.

## Navigation

Consult graphify-out/GRAPH_REPORT.md before navigating when present. Use graphify-out/graph.json structural maps and communities when available. Otherwise use targeted repository discovery.

## Phase routing

| Phase | Callable Codex role | Definition in this project |
| --- | --- | --- |
| Intake | `sf-intake-agent` | `agents/sf-intake-agent.md` |
| Business | `sf-business-agent` | `agents/sf-business-agent.md` |
| UX/UI | `sf-ux-ui-agent` | `agents/sf-ux-ui-agent.md` |
| Architecture | `sf-architect-agent` | `agents/sf-architect-agent.md` |
| Orchestration | `sf-orchestrator-agent` | `agents/sf-orchestrator-agent.md` |
| Implementation | `sf-implementation-agent` | `agents/sf-implementation-agent.md` |
| QA | `sf-qa-verification-agent` | `agents/sf-qa-verification-agent.md` |
| Release | `sf-release-agent` | `agents/sf-release-agent.md` |
| Operations | `sf-operations-agent` | `agents/sf-operations-agent.md` |
| Defect triage | `sf-defect-triage-agent` | `agents/sf-defect-triage-agent.md` |

Search the project skills/catalog.yaml, then available local skills before broader discovery. Read selected skill instructions, review external candidates and record exact skill revisions in GitHub. Templates live under the project templates directory. Generalists own phase decisions and integrate specialist results.

Follow the included operating guide's skill-selection and execution procedure. Resolve catalog instruction paths against the project skills directory. Inspect project-local .agents/skills and .claude/skills and the host's installed skill list, then use find-skills or external candidates when a gap remains. Supply the task and approved inputs, follow the chosen SKILL.md and relevant resources, and record its source revision, result and owner decision. Read skills outside the project from their actual host-provided or reviewed source paths.

## Architecture interviews

For every architecture phase, involve the owner before settling material design decisions. Ask one question at a time. Explain why the choice matters, recommend an option, and describe the practical tradeoffs and viable alternatives. Wait for the owner's answer before treating a choice as settled. Record decisions and open questions as the interview progresses. Present the resulting architecture and contracts for final owner approval before orchestration.

## Delivery rules

Archibot is a single-author project. The repository owner, `issacamara`, is the sole human approver. Record the owner's decisions from chat against the exact artifact commit or PR head. GitHub branch protection applies independently. If it requires a review the owner cannot submit on their own PR, ask the owner how to resolve the repository setting.

Human gates cover intake, business, UX/UI, architecture, merge and production promotion. The approved intake-only PR may merge without a separate human merge decision as described in the operating guide. Record actual decisions in GitHub against the exact artifact commit or PR head and check conditions before proceeding. A stale approval requires a new decision. QA recommends the quality outcome before the human merge gate.

Orchestration creates one branch from remote development per epic. A small `lane:fast` issue that meets the operating guide's fast-lane conditions skips the epic and targets development directly with one exact-head approval. Confirm every merge decision with `scripts/check_gate.py` before merging. Implement each issue in a dedicated detached worktree and use a temporary remote branch for its PR into the epic. Retain the worktree and PR while blocked, then repeat checks, QA and approval before retrying. After GitHub confirms the merge, safely remove the clean worktree and temporary branch under the operating guide. Link requirements, issues, PRs, CI, deployment and defects.

Implementation requires passing tests, lint, build and security scanning. Record per-criterion evidence. Missing checks remain incomplete. When every required issue PR has merged into the epic, open one epic PR into development for combined QA and its own human approval. Follow the operating guide to recover a blocked epic PR and verify the development deployment after merge. Production promotion uses a separately approved PR into main.

The selected target is gcp for both environments. Terraform is mandatory. Architecture defines resources, state, locking, access, credentials, review/apply, verification and recovery. Define deployment verification, failure handling and rollback before deployment.

Save reusable business, UX and architecture artifacts in docs. Each .puml diagram has Archify outputs in the same directory when Archify is available; otherwise record the missing visual as a gap. Produce one visual per phase PR; when Archify is installed QA fails a phase PR without it. Implementation updates affected sources and visuals together. Follow the operating guide for generation and review. Use stable BR/UX requirement IDs, ADR-001-short-title.md for decisions and GitHub issue/PR numbers for work. Create directories when their content is needed.

For emergencies follow the included operating guide's main-based hotfix process, including checks, exact-head production approval, deployment verification and the linked development follow-up PR with its own merge decision.
