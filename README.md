# Waystack

[![CI](../../actions/workflows/ci.yml/badge.svg)](../../actions/workflows/ci.yml)

**The problem.** A developer who moves into an unfamiliar stack (say, from frontend work to Python backends, or into AI engineering) rarely knows what to learn, in what order, or whether they are getting anywhere.

**What Waystack does.** It compares what you already know with where you want to go, turns the difference into a step-by-step learning path, and keeps that path up to date as you make progress or change your mind.

**How it works:**

1. **Skill profile.** You record the skills you have, how well you know each one (Beginner to Expert) and for how many years, and your goal: a role, a project, or a new stack.
2. **Gap analysis.** Waystack looks up your goal in a skill graph (a fixed tree of known skills, such as JavaScript > Node.js > Next.js) and lists the skills you are missing. You can add or remove skills, including ones the graph does not know, such as Rust.
3. **Learning path.** The missing skills become ordered steps, basics first, each with a checkpoint (a small task that proves the step) and resources.
4. **Progress check.** You mark a step done, or send evidence for review. Waystack tells you the step is done and what comes next; when your goal or skills change, it rebuilds the path and shows what changed.
5. **AI agent.** An AI model turns a goal in your own words into skills, asks a few follow-up questions, writes steps for your goal and reviews your evidence. When the AI fails or is switched off, every screen still works with a standard result and a visible "AI is unavailable" notice.

## What else it does

- **Runway and learning deadline:** say how long you have, and the path shows which steps fit before your deadline.
- **Domains:** record the industries you know (fintech, healthtech…) and aim a roadmap at one.
- **Market demand:** recent job posts reorder the path by what employers ask for and suggest skills outside your goal.
- **Target companies:** add up to five companies and see which skills their current job posts ask for.
- **Product needs:** for a project goal, the path starts with what the first working version needs.
- **GitHub import:** suggest skills from a public GitHub account; nothing is added until you confirm.
- **Model choice:** pick which configured AI model answers you first.

The [manual test guide](docs/testing/manual-test-guide.md) walks through every feature in a browser. The decisions behind them, and why, are in the [decision log](.worklog/README.md); the challenge brief is [`docs/CHALLENGE.md`](docs/CHALLENGE.md).

## Stack

Python only: FastAPI, SQLModel on SQLite with Alembic migrations, LangChain + LangGraph (LangSmith tracing optional), Jinja2 + HTMX templates styled with Tailwind CSS (compiled by the standalone Tailwind CLI, no Node).

## Run it locally

You need [uv](https://docs.astral.sh/uv/) (it installs Python 3.12+ and the dependencies) and `make`.

```sh
make dev
```

This installs the dependencies, sets the repo's git hooks (local config only), checks your environment, builds the CSS, **resets** the local database `waystack-dev.db` to the demo data, and starts the app on <http://127.0.0.1:8000>. Pick one of the three invented demo developers (`@example.com`) and go.

- Next time, to keep your data: `uv run fastapi dev app/main.py` (the app migrates its database at startup). `make seed` resets the demo data again.
- `make help` lists every target; `make test` and `make lint` run the tests (no network or keys needed), ruff and pyright.
- Docker: `make up` serves the same app on <http://127.0.0.1:8000>; `make seed-docker` loads the demo data into it.

**Keys are optional.** With none, the app runs with the standard results. To turn features on, copy `.env.example` to `.env` (gitignored, never commit it) and set only what you use:

| Name | Turns on |
| --- | --- |
| `ANTHROPIC_API_KEY` | the AI (default provider) |
| `LLM_PROVIDER`, `LLM_MODEL`, `LLM_FALLBACKS` with `OPENAI_API_KEY`, `GOOGLE_API_KEY`, `OPENROUTER_API_KEY` or `OLLAMA_BASE_URL` | another model, or backup models tried in order |
| `LLM_DEADLINE_SECONDS`, `LLM_TIMEOUT_SECONDS`, `LLM_MAX_RETRIES` | how long one page waits for the AI in all (default 30 s; each step's text is its own call, side by side) and for each call (4 s, 2 retries); `(retries + 1) x timeout` must stay under the deadline |
| `TAVILY_API_KEY` | job market search, target companies, step resources, reading evidence links |
| `GITHUB_TOKEN` | a higher GitHub rate limit for the import (it works without one) |
| `SESSION_SECRET` | sessions that survive a restart |
| `LANGSMITH_TRACING`, `LANGSMITH_API_KEY` | LangSmith traces (they include the goal and evidence text you type) |
| `SENTRY_DSN` | Sentry error reports (unhandled errors only, scrubbed of request data and your input) |

`.env.example` explains every name and its default. `make check-env` checks your settings without printing any value.

**See the AI fail on purpose.** Start with `AI_OUTAGE=true uv run fastapi dev app/main.py`: every AI call fails at once and each AI-backed screen shows the "AI is unavailable" notice with its standard result.

**Local only.** By design there are no accounts: anyone who can reach the app can open any profile. Keep it on `127.0.0.1`, as `fastapi dev` and `compose.yaml` do.

## For developers

- **Schema:** change `app/models.py`, then `uv run alembic revision --autogenerate -m "<change>"`, review the file, and `uv run alembic check`. Agents use their own database file (`waystack-agent.db`, via `DATABASE_URL`), so they never touch yours.
- **Styles:** the compiled `app/static/css/app.css` is committed; after changing classes in `app/templates/`, run `make css` (or `uv run python scripts/build_css.py --watch`).
- **AI evaluation:** `uv run python -m evals.goal_interpretation` scores how well goals are turned into skills.
- **CI:** [`.github/workflows/ci.yml`](.github/workflows/ci.yml) runs on every pull request and push to `develop` and `main`: ruff, ruff format, pyright, the full pytest suite (slow tests too; no network, no keys), one Alembic head with `upgrade head` and `check` on a throwaway SQLite file, the worklog checks, and a CSS rebuild that must leave `app/static/css/app.css` unchanged.
- **Agent setup:** the Claude Code configuration lives in `CLAUDE.md`, `.claude/`, `.githooks/` and `scripts/`; redacted session logs are in `agent-logs/`.
