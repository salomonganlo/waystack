# Waystack — learning paths in an unfamiliar stack

Hackathon entry (brief: @docs/CHALLENGE.md). Deadline **Wed 9 Dec 09:00 CET**; aim to submit Tue 8 Dec.
Solo. Stack: **Python only** — FastAPI, SQLModel/SQLite, LangChain + LangGraph, LangSmith (optional), Jinja2 + HTMX UI. No Node/TypeScript anywhere (an entry outside the assigned stack is discarded).

## What must work (all 5 shown on screen in the demo)
1. **Skill profile** — store skills, levels, experience, and a goal: a role, a project, or a new stack.
2. **Gap analysis** — missing skills for the goal, starting from `skills.json` (walk `parent_id`; parents can appear after children). The user can add and remove skills; skills not in the graph (e.g. Rust, Elixir) go in a `custom_skills` table.
3. **Learning path** — ordered steps to close the gap.
4. **Progress check** — says when a step is done, what comes next, and what happens when the path changes.
5. **Agent feature** — shows how the LLM changes the experience, and **still works when the LLM call fails** (deterministic fallback + visible "AI unavailable" notice). Both are scored.

Priority: the 5 capabilities → idiomatic code → LLM failure handling → extensions (`docs/backlog.md`, only after `/capability-check` passes).

## Hard rules (hooks enforce them; don't work around a block — fix the cause)
- **No secrets** in code, logs, the DB, or the chat. Keys come from env via `pydantic-settings`; `.env` is gitignored and never read or written by you. Use `.env.example` for names.
- **Never rewrite git history**: no rebase, amend, squash, reset --hard, force-push. Fix mistakes with a new commit or `git revert`.
- `skills.json`, `STACK_TIERS.md`, `docs/CHALLENGE.md` are read-only.
- No client code or client data. Demo data is invented (`@example.com`).
- No personal details (names, emails, home paths, account IDs) in the worklog or `agent-logs/`.
- These rules stay worded as prohibitions in this file; skills such as `writing-for-agents` or `retro` never trim or reword them.

## Decision log (`.worklog/README.md`) — part of the score
- Before each commit ask: **does this commit carry out a decision?** If it is a real choice between options and is not logged yet → run `/decision` first (log goes in the same commit or an earlier one).
- Commit with `/commit`: `Decision: Dn` trailers are the **last lines** of the message (the commit-msg hook rejects anything else).
- Record in "Agent's role" where the user steered or overruled you. Never edit "Commits" by hand: the pre-commit hook fills it from history on the next commit.
- Keep it under 200 lines and kind to read.

## Commands
- `uv sync` · `uv run fastapi dev app/main.py` · `uv run pytest` · `uv run ruff check` · `uv run pyright`
- `python3 scripts/check_submission.py [--brief|--final]` — rule status
- Fresh clone: `git config core.hooksPath .githooks && git config pull.rebase false && git config pull.ff only`

## Workflow
- Test-first (`tdd` skill). Acceptance tests: `tests/acceptance/test_cap_<profile|gap|path|progress|agent>.py`. Mark an intentional red test `@pytest.mark.wip` (the Stop hook skips it).
- Look up FastAPI / LangChain / LangGraph / LangSmith / Pydantic APIs with context7 (`find-docs`) before writing code — they change often.
- Before a decision's last commit: `python-idiom-reviewer` subagent (or `code-review` / `simplify`). Before submitting: `security-review`, `/submission-check`.
- Session logs are exported and redacted into `agent-logs/` automatically; commit them. Before the final commit run `/export-logs`.

## Agent skills

Third-party skills from `mattpocock/skills` live in `.agents/skills/` (symlinked into `.claude/skills/`), adapted to this repo. Every commit they make goes through `/commit`. Don't run `setup-matt-pocock-skills` again: it would overwrite `docs/agents/`.

### Issue tracker

GitHub Issues on the public repo, via the gh CLI (needs origin set). See `docs/agents/issue-tracker.md`.

### Triage labels

Default five roles: needs-triage, needs-info, ready-for-agent, ready-for-human, wontfix. See `docs/agents/triage-labels.md`.

### Domain docs

Single-context: root `CONTEXT.md` + `docs/adr/`; decisions are logged in `.worklog/README.md` first. See `docs/agents/domain.md`.
