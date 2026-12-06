---
name: merge-develop
description: "This project's merge procedure: a plain merge of develop, a Tailwind CSS rebuild, regenerated worklog Commits lines and a single Alembic head. Use when merging develop into a branch or resolving an in-progress merge conflict in this repo."
---

Bring a branch up to date with `git fetch origin && git merge --no-commit --no-ff origin/develop`: a plain merge, never a rebase. `--no-commit --no-ff` stops every merge before its commit, a clean one or a fast-forward too, so the pre-commit hook (worklog sync, conflict-marker and Alembic-head guards) runs on the merge commit. Then follow the steps below; with no conflicts, skip to step 4. A merge stopped by the `pre-merge-commit` hook is finished the same way.

1. **See the current state** of the merge. Check git history, and the conflicting files.

2. **Find the primary sources** for each conflict. Understand deeply why each change was made, and what the original intent was. Read the commit messages, check the PRs, check original issues/tickets.

3. **Resolve each hunk.** Preserve both intents where possible. Where incompatible, pick the one matching the merge's stated goal and note the trade-off. Do **not** invent new behaviour. Always resolve; never `--abort`. Files this project regenerates follow the project notes below.

4. Discover the project's **automated checks** and run them — typically typecheck, then tests, then format. Fix anything the merge broke.

5. **Finish the merge.** Stage everything and commit through the Skill tool "commit", every time, even when nothing conflicted. This repo merges only: history is never rebased or rewritten. Never push: the orchestrator pushes after review.

## Project notes

- `app/static/css/app.css` is generated: take either side, run `uv run python scripts/build_css.py`, and stage the result.
- `.worklog/README.md` **Commits:** lines are generated: take either side. The pre-commit hook (`scripts/sync_decision_commits.py`) refills them from history. Every other worklog line is merged by hand, both sides kept.
- Alembic: after every merge, `uv run alembic heads` lists exactly one head. With two, set the `down_revision` of this branch's new migration to the other head.
- The pre-commit hook refills the worklog Commits lines and rejects staged conflict markers and a second Alembic head. git skips it for a merge it commits on its own, so the `pre-merge-commit` hook stops every such merge: it stays in progress, and you finish it with step 5. Only `git merge --no-verify` gets past that; the `post-merge` hook then warns, and you fix it in a follow-up commit. The Stop hook skips the test suite while a merge is in progress.
