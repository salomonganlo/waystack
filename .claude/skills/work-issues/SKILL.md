---
name: work-issues
description: Implement every open GitHub issue one by one, each on its own git-flow feature branch through a red-green-refactor subagent, gated by the spec-reviewer and a live check in Chrome before a PR into develop, then turns each issue's feedback into prioritised follow-up ticket proposals.
disable-model-invocation: true
---

# Work issues

You are the **orchestrator**. Subagents write the code; you own branches, reviews and PRs. Issues run **strictly one at a time**: the next issue starts only once the current one has a PR.

Git flow: `main` is the production branch, `develop` the integration branch. Every feature branches from `develop` and returns to it by PR.

## 1. Preflight

1. `git status`. The tree is clean apart from `agent-logs/` changes. Anything else: stop and ask the user what to do with it.
2. `git fetch origin`. If `develop` exists on origin, `git switch develop && git pull --ff-only`. If not, create it from `main` (`git switch main && git pull --ff-only && git switch -c develop && git push -u origin develop`).
3. Fetch the queue: `gh issue list --state open --limit 100 --json number,title,labels,milestone,body`.
4. Drop from the queue, and note for the final report:
   - issues labelled `needs-triage`, `needs-info`, `ready-for-human` or `wontfix`;
   - issues that already have an open PR (`gh pr list --state open --search "<number> in:body"`);
   - issues labelled `in-progress`: **active elsewhere**, another session or agent is implementing them;
   - **parent/spec issues**, whatever their labels: an issue that open issues name under their `## Parent` heading, or whose body is a slice checklist of other issues (e.g. #1, #104, #113). They are specs, never implemented directly.
5. Find each remaining issue's **blockers**: the issues its body or comments name as `Blocked by #x`, `Depends on #x` or `After #x`. An issue is **ready** when every blocker is closed, and **waiting** otherwise.
6. Show the user the queue grouped by milestone, in pick order (rule below), each issue marked ready or waiting (with its open blockers), plus the dropped issues and their reason. Then start.

## Pick order

Always pick the **ready issue you judge most important now**, not the lowest number. A waiting issue is never started early, however important.

**Milestone first.** Work the earliest open milestone, ordered by version (v0.0.2 before v0.0.3). Issues with no milestone come after every milestone, except those that rule 1 below covers: they keep top priority. A ready issue in a later milestone waits while the earlier milestone still has a ready issue. When the earlier milestone has only waiting issues left, say so and ask the user before moving to the next milestone.

Within the milestone, weigh, in this order:
1. **What the product needs most:** a gap in one of the five capabilities or the LLM-failure fallback; security, data loss or races; anything that blocks commits or CI.
2. **How much it unblocks:** an issue that other open issues are `Blocked by` goes before one nothing waits on.
3. **The `priority:` label** (high > medium > low > none). The label is an input, not the rule: overrule it when 1 or 2 say so, and say why.
4. **Cost:** with similar value, the smaller issue goes first.
5. Tie: the lower number.

Before each pick, tell the user which issue you picked and why in one line, plus the next two in line, so they can reorder.

Right before claiming the pick (2a), re-check its labels with `gh issue view N --json labels`: if another session claimed it since preflight, skip it as active elsewhere and pick again.

Tickets created from proposals (2e) join the queue and are weighed by the same rule as every other issue.

When no ready issue is left, stop: report every still-waiting issue with its open blockers.

Before each pick, re-check the blockers of waiting issues with `gh issue view <x> --json state`: a blocker closes when the user merges its PR, which can happen while you work. A blocker that only has an open PR still counts as open, because its code is not in `develop` yet.

GitHub auto-closes `Closes #N` only on merges into the default branch (`main`). So for each of this run's PRs that the user has merged into `develop` (`gh pr view <PR> --json state,mergedAt`), close its issue yourself: `gh issue close N --comment "Done in #PR (merged into develop)."`.

A merge into `develop` makes every other open PR of the run **stale**. Before the next pick, tell the user which PRs must not be merged yet, then bring each one up to date (below). Its implementer merges and commits via SendMessage; if that agent is gone, a fresh `general-purpose` agent (no `model` override: it inherits Opus 5.5) does. When the merge changed code, re-run 2c on the PR. Then you push it (2d checks).

## Up to date with develop

Parallel branches merge without a git conflict yet still collide: two migrations on the same parent, a stale generated API description. On the feature branch:

1. `git fetch origin && git merge --no-commit --no-ff origin/develop` (a plain merge that stops before its commit, so the pre-commit guards run). Follow the Skill tool "merge-develop", even with no conflicts.
2. `uv run python scripts/export_openapi.py`: the new `frontend/openapi.json` replaces both sides.
3. If the branch adds a migration, set its `down_revision` to develop's head, so that `uv run alembic heads` lists exactly one head.
4. `uv run pytest`, `uv run ruff check`, `uv run pyright` pass; commit through the Skill tool "commit".

Done when `git merge-base --is-ancestor origin/develop HEAD` succeeds, one Alembic head is listed, and the suite is green.

## 2. Per issue

Take the next issue by the pick order. Let `N` be its number and `slug` a 3–5 word kebab-case version of its title.

### 2a. Branch

`git switch develop && git pull --ff-only && git switch -c feature/N-slug`. The branch exists before the subagent starts.

Then **claim** the issue, so no other session or agent picks it. If the label is missing, create it once: `gh label create in-progress --description "An agent is implementing this issue"`. Then `gh issue edit N --add-label in-progress` and `gh issue comment N --body "Started on feature/N-slug."`.

**Release** the claim when the run gives the issue up (review or live check FAIL after the last fix round, BLOCKED, or the branch abandoned: left unpushed with no PR coming): `gh issue edit N --remove-label in-progress` and a comment saying why (e.g. `Released: spec review FAIL after 2 fix rounds.`). The claim stays while the PR is open; closing the issue ends it. A claim left by a crashed or interrupted session is released by hand the same way, once the user confirms nothing works on it. Comments carry project content only (no names, paths or account IDs).

### 2b. Implement (subagent)

Dispatch a `general-purpose` agent (foreground, no `model` override: it inherits Opus 5.5) with this prompt, filled in. Every subagent brief (implementer, fix round, up-to-date merge, chore or worktree agent) omits `git push` (only you push) and carries the `DATABASE_URL` sentence below (D34; `guard_database.py` blocks alembic, seed and app commands aimed at the developer's `waystack_dev`, the default without a `DATABASE_URL`, or `waystack-dev.db`).

> Implement GitHub issue #N on the already checked-out branch `feature/N-slug`, in /path/to/repo. Read it with `gh issue view N --comments`, then `CONTEXT.md`, the relevant ADRs in `docs/adr/` and the earlier decisions in `.worklog/README.md`.
>
> Work in **red-green-refactor** vertical slices, following the `tdd` skill (call the Skill tool with "tdd"). There is no human to confirm seams with: choose the seams from the issue's acceptance criteria and the five capability seams, and list them in your report. For each slice: write one failing test and watch it go **red**; write the least code that turns it **green**; then **refactor** with the suite green. Acceptance tests for a core capability go in `tests/acceptance/test_cap_<profile|gap|path|progress|agent>.py`. Look up FastAPI / LangChain / LangGraph / Pydantic APIs with the `find-docs` skill before writing code against them.
>
> A schema change is one self-contained Alembic migration whose `down_revision` is develop's current head, `<head>`. While a test is intentionally red, mark it `@pytest.mark.wip`, and remove the mark once it is green. Before reporting, run `uv run pytest -m "not wip and not slow"`, and leave no conflict markers and no unmarked red test.
>
> Done means: every acceptance criterion of the issue has a test that asserts it, and `uv run pytest`, `uv run ruff check` and `uv run pyright` all pass.
>
> Run every alembic, seed or app command with `DATABASE_URL=sqlite:///<the checkout you work in>/waystack-agent.db` (the main checkout or your worktree: a path inside it, never another checkout's file) or a scratch file; seeding it needs `--configured-database`. pytest needs none. Commit through the Skill tool "commit" only (small commits per slice are fine). If the work carries out a choice that earns an ADR and has none, record it first through the Skill tool "domain-modeling", numbered above the highest ADR on every remote branch (`git fetch origin`, then `git ls-tree --name-only origin/<branch> docs/adr/`). Commit through the commit skill; never push. Stay on this branch: the orchestrator handles push, PR and branch changes. If the issue is ambiguous or blocked, stop and report BLOCKED with the question.
>
> Report: seams tested, tests added, commits (short hashes), ADRs added, rules you chose where the issue was silent, review items you did not apply, and anything left open.

Fill in `<head>` from `uv run alembic heads` on `develop`. Keep the agent's ID: fixes go back to it via SendMessage, so it keeps its context.

If it reports BLOCKED, record the question for the final report, release the claim, run 2e, and go to the next issue.

### 2c. Review gate (spec-reviewer)

Reviews run on Opus, set in the reviewer agents' frontmatter: never pass a `model` when dispatching one.

First ask the implementer to bring the branch **up to date with develop** (procedure above), so the review sees what will be merged. Then dispatch the `spec-reviewer` agent with: issue number `N`, base branch `develop`. It returns `STATUS: PASS` or `FAIL`.

- **PASS** → 2c-live.
- **FAIL** → send the BLOCKING FINDINGS verbatim to the implementer via SendMessage, ask it to fix them test-first and commit, then dispatch a **fresh** `spec-reviewer` again. At most **2 fix rounds**. Still FAIL after that: leave the branch unpushed, record the findings for the final report, release the claim, run 2e, go to the next issue.

A FAIL never reaches a PR.

### 2c-live. Live check in Chrome

The tests use fakes, so a green suite can still ship a feature that fails in the browser (#181: every Tavily call sent the masked key). After the spec review passes and before you push, **you** check every acceptance criterion in the running app with Claude in Chrome. Call the Skill tool "anthropic-skills:chrome-browser" before the first browser step.

1. Start the branch's app from the checkout it lives in (the main checkout or the implementer's worktree), in the background, on its own port and database. A worktree gets the env file from `.worktreeinclude` when Claude Code creates it; one made before that has none, so copy nothing by hand: run from the main checkout after `git switch --detach <branch head>`, and `git switch develop` when done. Always give `DATABASE_URL` inline: the copied env file may name the developer's database. Never use port 8000 or the developer's `waystack_dev` (the default) or `waystack-dev.db`. Run `make website` in that checkout first: the app serves whatever build is there, and an older one silently shows the old website:
   `DATABASE_URL=sqlite:///<checkout>/waystack-agent.db uv run fastapi run app/main.py --host 127.0.0.1 --port 8002`
   The app reads the developer's keys from the env file by itself: never read, print or pass them. Seed only that database (`--configured-database`) if the check needs demo data.
2. Open `http://127.0.0.1:8002` in a new tab of your own. Use `127.0.0.1`, not `localhost`, so the session cookie stays apart from the developer's app. For each acceptance criterion with an effect on screen, follow the matching scenario of `docs/testing/manual-test-guide.md` if there is one. Record **PASS** or **FAIL** with the evidence: the text seen, or the request and its status from `read_network_requests`.
3. When the issue touches an AI or search path, check both runs: with the keys, then restarted with `AI_OUTAGE=true TAVILY_API_KEY=off` inline before the command. The outage switch does not stop Tavily's paid searches; `off` is no key, so they fail unpaid (an empty value is ignored, and the env file's key is used). Keep live AI calls to the few the criteria need.
4. A criterion with nothing to see (tooling, refactor, a guard) is "not visible: covered by `<test name>`".
5. Stop the server, and close your tabs.

- **All PASS** → 2d. The table goes in the PR body under **Live check**.
- **Any FAIL** → send the criterion and its evidence to the implementer via SendMessage as a fix round. The fix needs a test that would have caught it. Then run a fresh `spec-reviewer` and this live check again. These rounds count toward the same limit of **2 fix rounds** as 2c. Still FAIL after that: leave the branch unpushed, record the evidence for the final report, release the claim, run 2e, go to the next issue.
- **The browser is unavailable** (no extension connected, or a tool fails 2–3 times) → stop and ask the user. Never push without the live check unless the user says so for this issue.

### 2d. Pull request

1. `git fetch origin`. If `develop` moved since the update, have the implementer bring the branch up to date again. Push with `git push -u origin feature/N-slug` only when all hold:
   - the spec review status is PASS, and the live check (2c-live) passed;
   - `git status` is clean, apart from `agent-logs/` and `.claude/worktrees/`;
   - `git log origin/develop..HEAD` shows only this issue's commits;
   - `git merge-base --is-ancestor origin/develop HEAD` succeeds;
   - `uv run alembic heads` shows one head.

   Any failure goes to the implementer to fix first (the pre-push hook also rejects two Alembic heads).
2. Write the body with the Skill tool "pr". Add `Closes #N` on its own line, a short **Review** section carrying the spec-reviewer's RISKS FOR HUMAN REVIEWER, and the **Live check** table (criterion, PASS or not visible, evidence).
3. `gh pr create --base develop --head feature/N-slug --title "<issue title>" --body-file <tmp file>`.

The repo is public: the title and body carry only project content (no names, emails, home paths, account IDs, secrets or client data). Never merge the PR.

Report the PR to the user, run 2e, then `git switch develop` and take the next issue by the pick order. A waiting issue is never stacked on an unmerged feature branch.

### 2e. Proposed tickets

Turn this issue's feedback into **proposed follow-up tickets** for the user. Runs after 2d, and after a review FAIL or BLOCKED (their findings are the best material). Proposals never delay or block a PR.

**Sources:** the implementer's report (left open, rules it chose, review items not applied); the spec-reviewer's RISKS FOR HUMAN REVIEWER and non-blocking findings; what you noticed yourself (merge conflicts, ADR-number clashes).

**Filter.** Keep an item only if it is concrete, actionable and inside the project's scope: spec #1, the ADRs, the five capabilities, `docs/backlog.md` extensions. Drop style nits and anything this PR already fixed. Before proposing, search for an owner: `gh issue list --state open --search "<keywords>"`. When an open issue already covers the item, or the risk lands in its scope before it starts (e.g. a race in a page that issue builds), propose a comment or extra acceptance criteria on that issue instead of a new ticket.

**Priority**, each with a one-line reason:
- **high**: central to the five capabilities; security, data loss, races, performance.
- **medium**: between high and low.
- **low**: a nice add-on or polish.

**Shape** (the repo's issue style, see `gh issue view 3`): title; priority and reason; `## Parent` (#1); `## What to build` (short); `## Acceptance criteria` (testable checkboxes); `## Blocked by` (real blockers only); `## Source` (issue/PR and the report that raised it). An addition to an existing issue gives the target number and the comment or criteria to add.

**Present, then create on approval.** Show a compact table sorted high → low (priority, title, source), with full bodies on request. Write to GitHub only what the user approves (D8). An approved ticket gets `ready-for-agent`, or `needs-triage` if the user says it needs discussion, plus `priority:high|medium|low`; create a missing priority label with `gh label create` once the user has approved the first ticket. Tickets are public: project content only (no names, emails, home paths, account IDs, secrets or client data).

Keep every proposal and its outcome (created as #x / comment on #x / declined / pending) for the final report.

## 3. Final report

One table, one row per issue from the fetched list: number, title, outcome (`PR #x` / `review FAIL` / `live check FAIL` / `BLOCKED` / `waiting on #x` / `active elsewhere` / `skipped`), and the reason or PR link. Below it, the open questions and review findings the user must act on, the PRs not yet up to date with `develop` (merge none of them until it is), then a **Proposed tickets** table: every proposal from the run with priority, title, source and outcome (created as #x / comment on #x / declined / pending).
