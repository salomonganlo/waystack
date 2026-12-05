---
name: commit
description: Create a git commit that follows the hackathon rules — decision trailers as the last lines, no history rewriting, no secrets, session logs included. Use for every commit in this repo.
---

# Commit

1. `python3 scripts/sync_decision_commits.py` (fills Commits fields from history), then `git status` and `git diff --cached` / `git diff`. Stage only related files by name (no `git add -A` of unknown files). Include any new files in `agent-logs/`.
2. Ask: **does this commit carry out a decision?** Check `.worklog/README.md`.
   - Carries out a logged decision → add its trailer.
   - Carries out a real, unlogged choice → run `/decision` first and stage the worklog in this commit.
3. Message: imperative subject ≤ 72 chars, blank line, short body (why, not what). Then a blank line and one `Decision: Dn` line per decision as the **very last lines** — nothing after them (no Co-Authored-By; attribution is turned off in settings).
   ```
   Add gap analysis over the skill graph

   Walks parent_id so goal skills include their ancestors.

   Decision: D3
   ```
4. Commit with a heredoc: `git commit -F - <<'MSG' … MSG`. Never `--amend`, `--no-verify`, rebase or force-push. Subagents never push: only the orchestrator does. If a hook rejects the commit, fix the cause and make the commit again.
5. Report the short hash. You never edit a "Commits" field by hand: the pre-commit hook runs `scripts/sync_decision_commits.py`, which fills every decision's field from `git log --grep "Decision: Dn"` and stages the worklog, so the next commit records this one. If the hook says the worklog has unstaged edits, run the command it prints, then commit again.
