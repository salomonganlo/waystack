---
name: commit
description: Create a git commit that follows this repo's rules — a clear message, no secrets, no history rewriting. Use for every commit in this repo.
---

# Commit

1. `git status` and `git diff --cached` / `git diff`. Stage only related files by name (no `git add -A` of unknown files). Leave new files in `agent-logs/` out: session logs are no longer published (D66).
2. Does this commit carry out a real choice between options that is not recorded yet? Run `/decision` first and stage the entry in this commit or an earlier one.
3. Message: imperative subject ≤ 72 chars, blank line, short body (why, not what), with the issue number. No Co-Authored-By; attribution is turned off in settings.
   ```
   Add gap analysis over the skill graph

   Walks parent_id so goal skills include their ancestors (#5).
   ```
4. Commit with a heredoc: `git commit -F - <<'MSG' … MSG`. Never `--amend`, `--no-verify`, rebase or force-push. Subagents never push: only the orchestrator does. If a hook rejects the commit, fix the cause and make the commit again.
5. Report the short hash.
