---
name: commit
description: Create a git commit that follows the hackathon rules — decision trailers as the last lines, no history rewriting, no secrets, session logs included. Use for every commit in this repo.
---

# Commit

1. `git status` and `git diff --cached` / `git diff`. Stage only related files by name (no `git add -A` of unknown files). Include any new files in `agent-logs/`.
2. Ask: **does this commit carry out a decision?** Check `.worklog/README.md`.
   - Carries out a logged decision → add its trailer.
   - Carries out a real, unlogged choice → run `/decision` first and stage the worklog in this commit.
3. Message: imperative subject ≤ 72 chars, blank line, short body (why, not what). Then a blank line and one `Decision: Dn` line per decision as the **very last lines** — nothing after them (no Co-Authored-By; attribution is turned off in settings).
   ```
   Add gap analysis over the skill graph

   Walks parent_id so goal skills include their ancestors.

   Decision: D3
   ```
4. Commit with a heredoc: `git commit -F - <<'MSG' … MSG`. Never `--amend`, `--no-verify`, rebase or force-push. If a hook rejects the commit, fix the cause and make the commit again.
5. Report the short hash. If it closes a decision, note that its "Commits" field needs updating in a later commit.
