# Waystack

Build learning paths in an unfamiliar stack: store a skill profile, find the gap to a goal (a role, a project or a new stack) starting from a skill graph, follow a learning path, track progress, with an LLM agent that personalises it and keeps working when the LLM fails.

**Stack:** Python — FastAPI, SQLModel (SQLite), LangChain + LangGraph, LangSmith (optional), Jinja2 + HTMX, Tailwind CSS (standalone CLI, no Node).

The original challenge brief is in [`docs/CHALLENGE.md`](docs/CHALLENGE.md); the decision log is in [`.worklog/README.md`](.worklog/README.md).

## Run locally

TODO — filled in as the app is built (uv sync, env setup, start command, no-key mode with Ollama or the deterministic fallback).

### Database migrations

The schema is managed by [Alembic](https://alembic.sqlalchemy.org/) in batch mode, so column changes work on SQLite. The app upgrades its database (`DATABASE_URL`, default `waystack.db`) to the latest revision when it starts; the tests build theirs the same way.

```sh
uv run alembic upgrade head                                  # migrate without starting the app
uv run alembic revision --autogenerate -m "Add goal table"   # after changing app/models.py; review the file
uv run alembic check                                         # models and migrations agree
```

A `waystack.db` made before migrations existed has the tables but no revision: delete it (demo data only), or run `uv run alembic stamp head` once.

### Styles (Tailwind CSS, no Node)

The compiled stylesheet `app/static/css/app.css` is committed, so a fresh clone renders styled pages with no build step. After changing classes in `app/templates/`, rebuild it:

```sh
uv run python scripts/build_css.py           # one minified build
uv run python scripts/build_css.py --watch   # rebuild on every template change while developing
```

The `tailwindcss` command comes from the `pytailwindcss` dev dependency, which downloads Tailwind's official standalone binary (checksum-verified) on first use; the script pins the Tailwind version. There is no `package.json` and no npm. The Tailwind input is `app/styles/app.css` (Tailwind v4, configured in CSS). A slow test (`uv run pytest -m slow`) fails if the committed stylesheet is out of date.

## LLM providers

Set `LLM_PROVIDER` and `LLM_MODEL` in your own env file (copy `.env.example`): `ollama`, `openai`, `anthropic`, `google_genai` or `openrouter`, with your own key. `LLM_FALLBACKS` lists providers to try next. With no working provider the app still serves gap analysis and the learning path, and shows that AI is unavailable.

## Agent setup (Claude Code)

The agent configuration lives in this repo: `CLAUDE.md`, `.claude/` (settings, hooks, rules, skills, subagents), `.githooks/` and `scripts/`. Redacted session logs are in `agent-logs/`.

After cloning, enable the git hooks:

```sh
git config core.hooksPath .githooks
git config pull.rebase false && git config pull.ff only
```
