---
name: decision
description: Log a new decision (Dn) in .worklog/README.md using the challenge template. Use when a real choice between options was made (architecture, data, library, interface, testing, agent setup) and is not logged yet, before or with the first commit that carries it out.
---

# Log a decision

1. Read `.worklog/README.md`. The next ID is the highest `### Dn.` + 1 — no gaps, no reuse.
2. Check it is a real decision: at least two options were actually weighed. If not, don't log it; say so.
3. Append the entry at the end of `## Decisions` in the **compact layout**: a heading and four bullets, no blank lines, every field filled, fields on one bullet joined by ` · ` except Options considered, which follows Context after a full stop. The last entry in the worklog is a filled example; `python3 scripts/check_submission.py` reports any entry that leaves this layout.
   ```
   ### Dn. <short title of the choice>
   - **When:** day <1-5> (4 Dec = day 1) · **Area:** architecture, data, testing, tooling, interface, agent setup… · **Looking back:** — · **Context:** the problem or question. **Options considered:** option A; option B (≥2, separated by ';')
   - **Choice:** what was chosen · **Why:** reasons and accepted trade-offs
   - **Agent's role:** what the agent was asked to do, and where the user steered, corrected or overruled it (ask the user if unsure — be honest)
   - **Commits:** filled in the next commit
   ```
4. No names, emails, paths or personal details. Keep the file under 200 lines — tighten older wording if needed, never delete decisions.
5. Stage the worklog with the code that carries the decision out and commit with `/commit` (trailer `Decision: Dn`).
6. Leave "filled in the next commit" as is: the pre-commit hook (`scripts/sync_decision_commits.py`) replaces it with the short hashes on the next commit.
