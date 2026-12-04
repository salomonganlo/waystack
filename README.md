# Waystack

Build learning paths in an unfamiliar stack: store a skill profile, find the gap to a goal (a role, a project or a new stack) starting from a skill graph, follow a learning path, track progress, with an LLM agent that personalises it and keeps working when the LLM fails.

**Stack:** Python — FastAPI, SQLModel (SQLite), LangChain + LangGraph, LangSmith (optional), Jinja2 + HTMX.

The original challenge brief is in [`docs/CHALLENGE.md`](docs/CHALLENGE.md); the decision log is in [`.worklog/README.md`](.worklog/README.md).

## Run locally

TODO — filled in as the app is built (uv sync, env setup, start command, no-key mode with Ollama or the deterministic fallback).

## LLM providers

Set `LLM_PROVIDER` and `LLM_MODEL` in your own env file (copy `.env.example`): `ollama`, `openai`, `anthropic`, `google_genai` or `openrouter`, with your own key. `LLM_FALLBACKS` lists providers to try next. With no working provider the app still serves gap analysis and the learning path, and shows that AI is unavailable.

## Agent setup (Claude Code)

The agent configuration lives in this repo: `CLAUDE.md`, `.claude/` (settings, hooks, rules, skills, subagents), `.githooks/` and `scripts/`. Redacted session logs are in `agent-logs/`.

After cloning, enable the git hooks:

```sh
git config core.hooksPath .githooks
git config pull.rebase false && git config pull.ff only
```
