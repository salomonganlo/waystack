---
name: submission-check
description: Full pre-submission audit against docs/CHALLENGE.md and the worklog rules. Use when the user asks if they are ready to submit, before the final push, and at least once on Tue 8 Dec.
---

# Submission check

1. Run `/export-logs`, then `python3 scripts/check_submission.py --final` and show the result.
2. Run `/capability-check`.
3. Spawn the `submission-auditor` subagent for an independent read of the repo against the rules.
4. Verify the decision links: for each Dn, `git log --oneline --grep="^Decision: Dn$"` lists commits and the worklog "Commits" field has those hashes; `git log --oneline -- .worklog/README.md` shows growth over several days.
5. Walk the manual checklist with the user and record answers:
   - repo pushed to a **public** GitHub repo; branches protected from force-push; merge commits only
   - README names the stack and the run steps work from a fresh clone (try it)
   - demo video ≤ 3 min, screen recording only, all 5 capabilities on screen, plus each extension, link hosted
   - stack entered in the submission form; submitted in the Proxify Hackathons app before **Wed 9 Dec 09:00 CET**
   - worklog "Looking back" fields filled, example removed, About table complete
6. Run the `security-review` skill on the branch.
7. Output a ✅/❌ list with the exact fix for each ❌. Never "fix" history to pass a check.
