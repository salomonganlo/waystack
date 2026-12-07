---
paths:
  - ".worklog/**"
---

# Worklog rules

- Compact layout, as in the template of `.claude/skills/decision/SKILL.md`, every field in this order: When, Area, Looking back, Context, Options considered (≥2), Choice, Why, Agent's role, Commits.
- IDs D1, D2… in the order decisions are made. Log in the same commit as the first code carrying it out, or earlier — never at the end.
- Only real choices that were weighed — not every small step.
- "Agent's role": what the agent was asked to do and where the user steered, corrected or overruled it. Be honest.
- "Commits": filled automatically by the pre-commit hook (`scripts/sync_decision_commits.py`) on the next commit. Never edit by hand, never amend.
- No names, emails, paths or other personal details. Under 200 lines. Write kindly for human readers.
