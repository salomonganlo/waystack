---
name: work-issues
description: Implement every open GitHub issue one by one, each on its own git-flow feature branch through a red-green-refactor subagent, gated by the spec-reviewer before a PR into develop.
disable-model-invocation: true
---

# Work issues

You are the **orchestrator**. Subagents write the code; you own branches, reviews and PRs. Issues run **strictly one at a time**: the next issue starts only once the current one has a PR.

Git flow: `main` is the production branch, `develop` the integration branch. Every feature branches from `develop` and returns to it by PR.

## 1. Preflight

1. `git status`. The tree is clean apart from `agent-logs/` changes. Anything else: stop and ask the user what to do with it.
2. `git fetch origin`. If `develop` exists on origin, `git switch develop && git pull --ff-only`. If not, create it from `main` (`git switch main && git pull --ff-only && git switch -c develop && git push -u origin develop`).
3. Fetch the queue: `gh issue list --state open --limit 100 --json number,title,labels,body`.
4. Drop from the queue, and note for the final report:
   - issues labelled `needs-triage`, `needs-info`, `ready-for-human` or `wontfix`;
   - issues that already have an open PR (`gh pr list --state open --search "<number> in:body"`).
5. Find each remaining issue's **blockers**: the issues its body or comments name as `Blocked by #x`, `Depends on #x` or `After #x`. An issue is **ready** when every blocker is closed, and **waiting** otherwise.
6. Show the user the queue in pick order (rule below), each issue marked ready or waiting (with its open blockers), plus the dropped issues and their reason. Then start.

## Pick order

Always pick the **lowest-numbered ready issue**. Issues are taken in ascending number order, but a waiting issue is passed over in favour of the next ready one, never started early.

Before each pick, re-check the blockers of waiting issues with `gh issue view <x> --json state`: a blocker closes when the user merges its PR, which can happen while you work. A blocker that only has an open PR still counts as open, because its code is not in `develop` yet.

When no ready issue is left, stop: report every still-waiting issue with its open blockers.

## 2. Per issue

Take the next issue by the pick order. Let `N` be its number and `slug` a 3–5 word kebab-case version of its title.

### 2a. Branch

`git switch develop && git pull --ff-only && git switch -c feature/N-slug`. The branch exists before the subagent starts.

### 2b. Implement (subagent)

Dispatch a `general-purpose` agent (foreground) with this prompt, filled in:

> Implement GitHub issue #N on the already checked-out branch `feature/N-slug`, in /path/to/repo. Read it with `gh issue view N --comments`, then `CONTEXT.md` and the relevant `.worklog/README.md` decisions.
>
> Work in **red-green-refactor** vertical slices, following the `tdd` skill (call the Skill tool with "tdd"). There is no human to confirm seams with: choose the seams from the issue's acceptance criteria and the five capability seams, and list them in your report. For each slice: write one failing test and watch it go **red**; write the least code that turns it **green**; then **refactor** with the suite green. Acceptance tests for a core capability go in `tests/acceptance/test_cap_<profile|gap|path|progress|agent>.py`. Look up FastAPI / LangChain / LangGraph / Pydantic APIs with the `find-docs` skill before writing code against them.
>
> Done means: every acceptance criterion of the issue has a test that asserts it, and `uv run pytest`, `uv run ruff check` and `uv run pyright` all pass.
>
> Commit through the Skill tool "commit" only (small commits per slice are fine). If the work carries out a real choice between options that is not logged, call the Skill tool "decision" first. Stay on this branch: the orchestrator handles push, PR and branch changes. If the issue is ambiguous or blocked, stop and report BLOCKED with the question.
>
> Report: seams tested, tests added, commits (short hashes), decisions logged, and anything left open.

Keep the agent's ID: fixes go back to it via SendMessage, so it keeps its context.

If it reports BLOCKED, record the question for the final report and go to the next issue.

### 2c. Review gate (spec-reviewer)

Dispatch the `spec-reviewer` agent with: issue number `N`, base branch `develop`. It returns `STATUS: PASS` or `FAIL`.

- **PASS** → 2d.
- **FAIL** → send the BLOCKING FINDINGS verbatim to the implementer via SendMessage, ask it to fix them test-first and commit, then dispatch a **fresh** `spec-reviewer` again. At most **2 fix rounds**. Still FAIL after that: leave the branch unpushed, record the findings for the final report, go to the next issue.

A FAIL never reaches a PR.

### 2d. Pull request

1. `git push -u origin feature/N-slug`.
2. Write the body with the Skill tool "pr". Add `Closes #N` on its own line and a short **Review** section carrying the spec-reviewer's RISKS FOR HUMAN REVIEWER.
3. `gh pr create --base develop --head feature/N-slug --title "<issue title>" --body-file <tmp file>`.

The repo is public: the title and body carry only project content (no names, emails, home paths, account IDs, secrets or client data). Never merge the PR.

Then `git switch develop` and take the next issue by the pick order. A waiting issue is never stacked on an unmerged feature branch.

## 3. Final report

One table, one row per issue from the fetched list: number, title, outcome (`PR #x` / `review FAIL` / `BLOCKED` / `waiting on #x` / `skipped`), and the reason or PR link. Below it, the open questions and review findings the user must act on.
