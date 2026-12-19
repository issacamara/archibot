# Acceptance evidence

- [ ] **AC-1** — [Observable criterion]
  - Result — Pending | Pass | Fail
  - Input — [Concrete input or precondition, including boundary cases such as empty, blank, maximum and malformed]
  - Expected — [Exact expected output or observable state]
  - Command — [Reproducible command or manual steps that produce the observation]
  - Evidence — [Test, CI, artifact or deployment link and candidate/version]
- [ ] **AC-2** — [Observable criterion]
  - Result — Pending | Pass | Fail
  - Input — [Concrete input or precondition]
  - Expected — [Exact expected output or observable state]
  - Command — [Reproducible command or manual steps]
  - Evidence — [Link or manual observation with performer, environment and version]

Check an item only when its result passes with supporting evidence. Every row names the input, expected value and a command someone else can rerun; a test name or a green CI link alone is not evidence. For implementation, link passing test, lint, build and security-scan results for the candidate. Record missing results as incomplete. Use more detailed evidence when risk or complexity warrants it.
