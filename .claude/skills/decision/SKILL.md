---
name: decision
description: Record a decision, in .worklog/README.md or as an ADR in docs/adr/. Use when a real choice between options was made (architecture, data, library, interface, testing, agent setup) and is not recorded yet, before or with the first commit that carries it out.
---

# Record a decision

1. Check it is a real decision: at least two options were actually weighed. If not, don't record it; say so.
2. Pick **one** place, never both:
   - hard to reverse, surprising without context and a real trade-off → an ADR, `docs/adr/NNNN-short-title.md` (highest number + 1), in the format of `.agents/skills/domain-modeling/ADR-FORMAT.md`;
   - any other real choice → the worklog, `.worklog/README.md`, at the end of `## Decisions`. The next ID is the highest `### Dn.` + 1: no gaps, no reuse.
3. A worklog entry uses the **compact layout**: a heading and three bullets, no blank lines, every field filled. `python3 scripts/check_submission.py` reports any entry that leaves it.
   ```
   ### Dn. <short title of the choice>
   - **When:** <date> · **Area:** architecture, data, testing, tooling, interface, agent setup… · **Looking back:** — · **Context:** the problem or question. **Options considered:** option A; option B (≥2, separated by ';')
   - **Choice:** what was chosen · **Why:** reasons and accepted trade-offs
   - **Agent's role:** what the agent was asked to do, and where the user steered, corrected or overruled it (ask the user if unsure — be honest)
   ```
4. If it reverses an earlier decision, name it ("this reverses D3").
5. No names, emails, paths or other personal details. Keep the worklog under 500 lines; never delete a decision.
6. Commit it with the code that carries it out, or earlier, with `/commit`. No trailer and no commit list to keep up.
