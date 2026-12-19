# Human decision

- **Gate** — Intake | Business | UX/UI | Architecture | Merge | Production promotion
- **Decision** — Approved | Changes requested | Rejected
- **Approved item** — [Artifact link and full 40-character commit SHA, or PR link and full 40-character head SHA]
- **Decision given** — [Date and time including timezone]
- **Source** — [Actual human decision in Codex and conversation link when available]
- **Recorded by** — [Agent or GitHub identity]
- **Conditions** — [Conditions or None]

Record the actual decision. `scripts/check_gate.py` matches the head from this field: use the full 40-character SHA (an unambiguous prefix of 7 or more characters also works). After posting, run `python scripts/check_gate.py <pr>` to confirm the decision landed on the intended pull request; it prints the matched record. Compare this item and its conditions with the current version before proceeding. A material change needs a new decision. This record uses the agreed agent-checked approval process.
