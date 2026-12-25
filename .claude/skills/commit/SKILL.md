---
name: commit
description: Create a git commit that follows this repo's rules — a clear message, no secrets, published history untouched, session logs included. Use for every commit in this repo.
---

# Commit

1. `git status` and `git diff --cached` / `git diff`. Stage only related files by name (no `git add -A` of unknown files). Include any new files in `agent-logs/`.
2. Does this commit carry out a choice that is hard to reverse, surprising and a real trade-off? Record it as an ADR in `docs/adr/` first (`domain-modeling` skill) and stage it in this commit or an earlier one.
3. Message: imperative subject ≤ 72 chars, blank line, short body (why, not what), with the issue number. No Co-Authored-By; attribution is turned off in settings.
   ```
   Add gap analysis over the skill graph

   Walks parent_id so goal skills include their ancestors (#5).
   ```
4. Commit with a heredoc: `git commit -F - <<'MSG' … MSG`. Never `--no-verify` or force-push. Never amend or rebase a commit that is on a remote, and never on `main` or `develop`; run a permitted amend or rebase as its own command, so that the guard can check it. Subagents never push: only the orchestrator does. If a hook rejects the commit, fix the cause and make the commit again.
5. Report the short hash.
