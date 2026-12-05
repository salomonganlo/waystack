---
name: merge-develop
description: "This project's merge procedure: a plain merge of develop, a Tailwind CSS rebuild, regenerated worklog Commits lines and a single Alembic head. Use when merging develop into a branch or resolving an in-progress merge conflict in this repo."
---

Bring a branch up to date with `git fetch origin && git merge --no-commit origin/develop`: a plain merge, never a rebase. `--no-commit` stops even a clean merge before its commit, so the pre-commit hook (worklog sync, conflict-marker and Alembic-head guards) runs on every merge. Then follow the steps below; with no conflicts, skip to step 4.

1. **See the current state** of the merge. Check git history, and the conflicting files.

2. **Find the primary sources** for each conflict. Understand deeply why each change was made, and what the original intent was. Read the commit messages, check the PRs, check original issues/tickets.

3. **Resolve each hunk.** Preserve both intents where possible. Where incompatible, pick the one matching the merge's stated goal and note the trade-off. Do **not** invent new behaviour. Always resolve; never `--abort`. Files this project regenerates follow the project notes below.

4. Discover the project's **automated checks** and run them — typically typecheck, then tests, then format. Fix anything the merge broke.

5. **Finish the merge.** Stage everything and commit through the Skill tool "commit", every time, even when nothing conflicted. This repo merges only: history is never rebased or rewritten.

## Project notes

- `app/static/css/app.css` is generated: take either side, run `uv run python scripts/build_css.py`, and stage the result.
- `.worklog/README.md` **Commits:** lines are generated: take either side. The pre-commit hook (`scripts/sync_decision_commits.py`) refills them from history. Every other worklog line is merged by hand, both sides kept.
- Alembic: after every merge, `uv run alembic heads` lists exactly one head. With two, set the `down_revision` of this branch's new migration to the other head.
- The pre-commit hook refills the worklog Commits lines and rejects staged conflict markers and a second Alembic head, but only on a commit it runs for. A merge git commits on its own (a plain `git merge` with no conflicts) skips it: the `post-merge` hook then only warns, and you fix it in a follow-up commit. The Stop hook skips the test suite while a merge is in progress.
