# Waystack

Build learning paths in an unfamiliar stack: store a skill profile, find the gap to a goal (a role, a project or a new stack) starting from a skill graph, follow a learning path, track progress, with an LLM agent that personalises it and keeps working when the LLM fails.

**Stack:** Python — FastAPI, SQLModel (SQLite), LangChain + LangGraph, LangSmith (optional), Jinja2 + HTMX, Tailwind CSS (standalone CLI, no Node).

The original challenge brief is in [`docs/CHALLENGE.md`](docs/CHALLENGE.md); the decision log is in [`.worklog/README.md`](.worklog/README.md). To check every scenario by hand in a browser, follow the [manual test guide](docs/testing/manual-test-guide.md).

## Run locally

The stack is Python only: FastAPI, SQLModel on SQLite with Alembic, LangChain + LangGraph, LangSmith (optional), Jinja2 + HTMX, Tailwind CSS (compiled by the standalone CLI, no Node). You need [uv](https://docs.astral.sh/uv/); it installs Python 3.12+ and the dependencies.

1. **Install:** `uv sync`
2. **Git hooks** (once per clone, the same lines as in [Agent setup](#agent-setup-claude-code)):
   ```sh
   git config core.hooksPath .githooks
   git config pull.rebase false && git config pull.ff only
   ```
3. **Environment:** the app runs with no keys at all (every AI call has a fixed fallback). To turn the AI on, copy `.env.example` to `.env` (gitignored; never commit it) and set only what you use: `ANTHROPIC_API_KEY` for the default provider, `TAVILY_API_KEY` to read evidence links and find resources, `SESSION_SECRET` (any long random string) to keep sessions across restarts. `GITHUB_TOKEN` is optional (it only raises GitHub's rate limit). Leave the other names empty.
4. **Seed the demo data:** `uv run python scripts/seed_demo.py --yes` resets the local `waystack-dev.db` and creates three invented developers (`@example.com`): a Python developer two steps into a Python backend roadmap, a frontend developer with a fresh AI engineer roadmap and an older React frontend one, and an empty profile for the onboarding demo. It refuses without `--yes` and for any other `DATABASE_URL`, and it never calls an LLM, Tavily or GitHub. Re-running gives the same state.
5. **Start the app:** `uv run fastapi dev app/main.py`, then open <http://127.0.0.1:8000> and pick a developer. The app migrates the database to the latest revision at startup.
6. **Check the code:**
   ```sh
   uv run pytest     # tests, with fakes: no network and no keys needed
   uv run ruff check # lint
   uv run pyright    # types
   ```

**One command (`make dev`, alias `make run`).** After cloning, `make dev` runs `make prepare`, seeds the demo data and starts the server on <http://127.0.0.1:8000>. `make prepare` is safe to repeat and never touches the database: it runs `uv sync`, sets the local git config (`core.hooksPath .githooks`, `pull.rebase false`, `pull.ff only`; never global), then `make check-env` and the Tailwind build (`make css`). `make setup` is `prepare` plus `make migrate`; `dev` skips the migration because the seed rebuilds the database at the latest revision, so it works even on a database stamped by another branch. `make migrate` upgrades `waystack-dev.db` to the latest revision; when the database is stamped with a revision this checkout does not have (migrated on another branch), it exits non-zero with one line naming `make seed`, which resets the database to the demo data. The check (`make check-env`) loads the same settings as the app and exits non-zero, naming the variable, for a malformed number, an unknown `LLM_PROVIDER`, a chosen provider without its key, or timeouts that do not fit `LLM_DEADLINE_SECONDS`. Missing optional keys are only warnings (no key means fallback mode), a missing `.env` is fine, and values are never printed. Run `make` or `make help` to list every target: `prepare`, `setup`, `migrate`, `dev`, `run`, `check-env`, `seed`, `test`, `lint`, `css`, `up`, `down`, `seed-docker`, `seed-docker-test`.

**Docker.** `make up` (`docker compose up --build`) serves the app on <http://127.0.0.1:8000>; it stays in the foreground, so use another terminal for the next command. The image is Python only (uv, multi-stage, non-root) and holds no env file: Compose passes your own `.env` through `env_file` if you have one, and keeps the SQLite database on the named volume `waystack-dev`, so it survives `make down` and a restart. A second service, `app-test` (profile `test`, port 8001, volume `waystack-test`), is for manual testing: `docker compose --profile test up`, and `make seed-docker-test` to reset its demo data. The container migrates the database at startup. To load the demo data, run `make seed-docker` (never automatic): it resets the volume's database, then restarts the app so it opens the new file. It passes `--configured-database` to the seed, which otherwise refuses any `DATABASE_URL` but the local default.

**Local only, no sign-in.** By design (D3) the app has no accounts or passwords: anyone who can reach it can pick any profile, read it and change it. It is a single-user tool for your own machine, so publish its port on `127.0.0.1` only, as `compose.yaml` does (`127.0.0.1:8000:8000`) and as `fastapi dev` does by default; never bind it to `0.0.0.0` or expose it on a network. Behind HTTPS, set `SESSION_HTTPS_ONLY=true` so the session cookie is marked `Secure`. htmx is served from `app/static/`, so the pages load no third-party script and work offline.

**Outage switch.** Set `AI_OUTAGE=true` (in the env file, or `AI_OUTAGE=true uv run fastapi dev app/main.py`) and every LLM call fails at once and each AI-backed screen shows the "AI is unavailable" notice with the reason "AI switched off" and the fixed fallback. The switch turns the LLM off only: Tavily searches (the job market posts, which are counted by keyword, and the step resources) still run; the linked-page read for the evidence review is skipped, since it only feeds the AI review. Unset it to turn the AI back on.

**LLM providers:** `anthropic` (default), `openai`, `google_genai`, `ollama` and `openrouter`, chosen with `LLM_PROVIDER` and `LLM_MODEL`; [LLM providers](#llm-providers) below lists the keys and fallbacks. Timeouts: LLM 4 s per call, Tavily 5 s per call, and 15 s for all the AI calls of one request.

### Database migrations

The schema is managed by [Alembic](https://alembic.sqlalchemy.org/) in batch mode, so column changes work on SQLite. The app upgrades its database (`DATABASE_URL`, default `waystack-dev.db`) to the latest revision when it starts; the tests build theirs the same way.

```sh
uv run alembic upgrade head                                  # migrate without starting the app
uv run alembic revision --autogenerate -m "Add goal table"   # after changing app/models.py; review the file
uv run alembic check                                         # models and migrations agree
```

A database made before migrations existed has the tables but no revision: delete it (demo data only), or run `uv run alembic stamp head` once.

### Three databases

SQLite stays, but each use gets its own file or Docker volume, so agent work never changes the data you test with (D34):

| Use | Database | How it is chosen |
| --- | --- | --- |
| You, locally (`make dev`, `make setup`, `make migrate`, `make seed`) | `waystack-dev.db` | the default of `DATABASE_URL` |
| Agents (alembic, seeds, a running app) | `waystack-agent.db` | `DATABASE_URL=sqlite:///<checkout>/waystack-agent.db` in the agent's brief; a hook blocks these commands when it is unset or names a dev file; seed with `--configured-database` |
| Docker: dev app (`make up`, port 8000) | volume `waystack-dev` | `compose.yaml` |
| Docker: manual testing (`docker compose --profile test up`, app on port 8001) | volume `waystack-test` | `compose.yaml`; `make seed-docker-test` resets it to the demo data |

The tests use a temporary file each; a guard fails any test that opens `waystack-dev.db`. An older `waystack.db` is no longer used: copy it to `waystack-dev.db` to keep its data, or delete it. The Docker volume `waystack-data` (the dev volume before D34) is no longer used either: to keep its data, copy `/data/waystack.db` out with `docker run --rm -v waystack_waystack-data:/from -v waystack_waystack-dev:/to alpine cp /from/waystack.db /to/` (volume names carry the Compose project prefix, shown by `docker volume ls`), or remove it yourself with `docker volume rm` once you do not need it.

### Styles (Tailwind CSS, no Node)

The compiled stylesheet `app/static/css/app.css` is committed, so a fresh clone renders styled pages with no build step. After changing classes in `app/templates/`, rebuild it:

```sh
uv run python scripts/build_css.py           # one minified build
uv run python scripts/build_css.py --watch   # rebuild on every template change while developing
```

The `tailwindcss` command comes from the `pytailwindcss` dev dependency, which downloads Tailwind's official standalone binary (checksum-verified) on first use; the script pins the Tailwind version. There is no `package.json` and no npm. The Tailwind input is `app/styles/app.css` (Tailwind v4, configured in CSS). A slow test (`uv run pytest -m slow`) fails if the committed stylesheet is out of date.

## LLM providers

The default is Anthropic Claude (`claude-haiku-5-5`): set `ANTHROPIC_API_KEY` in your own env file (copy `.env.example`). To change it, set `LLM_PROVIDER` (`anthropic`, `openai`, `google_genai`, `ollama` or `openrouter`) and `LLM_MODEL`, plus that provider's key. All five integrations are installed with the project (`uv sync`), so no provider needs an extra package. A provider without its key is skipped; an unknown provider stops the app at startup.

- `LLM_FALLBACKS`: `provider:model` pairs tried in order when the main model fails, e.g. `ollama:llama3.1`. A provider without its key is skipped.
- `LLM_TIMEOUT_SECONDS` (default 4) and `LLM_MAX_RETRIES` (0–2, default 2) apply to every model. `LLM_DEADLINE_SECONDS` (default 15) is the most one AI-backed request waits for all its AI calls together, and `TAVILY_TIMEOUT_SECONDS` (default 5) limits one Tavily call. The app refuses to start unless `(LLM_MAX_RETRIES + 1) × LLM_TIMEOUT_SECONDS` and `TAVILY_TIMEOUT_SECONDS` are both shorter than the deadline, so a fallback model still gets a turn.
- `AI_OUTAGE=true` makes every LLM call fail at once (Tavily searches still run; the linked-page read is skipped), to show the fallbacks in a demo.
- `LANGSMITH_TRACING=true` with `LANGSMITH_API_KEY` sends traces to LangSmith; off otherwise. See [LangSmith tracing](#langsmith-tracing).

With no working provider the app still works: a free-text goal is matched to the closest goal template by keyword, and the page shows "AI is unavailable right now — showing a standard result" with a short reason.

## Sentry error reporting

Optional and **off by default**: with no `SENTRY_DSN`, Sentry is not started and nothing leaves your machine (D24).

- **Turn on:** put `SENTRY_DSN` (a secret, from your Sentry project) in your own env file; optionally `SENTRY_ENVIRONMENT` (default `development`), `SENTRY_RELEASE` (unset: the SDK uses the current git commit) and `SENTRY_TRACES_SAMPLE_RATE` (default `0`, no performance traces). The app starts Sentry once at startup. Unset `SENTRY_DSN` (in your shell too) to turn it off.
- **What is sent:** only unhandled exceptions: the exception type (its message is replaced by `[Filtered]`), the stack (relative file name, module, function and line; no absolute paths, no local variables), the request method and path (no query string, body, headers or cookies) and the route, the environment and release, the SDK version and the list of installed Python packages, and the fixed server name `waystack` (never your hostname). No user, Python version or OS context is sent. A handled AI failure (the fallback and its notice) is not an error and sends no event. Only the FastAPI and Starlette integrations are on, so the AI-provider, LangChain, LangGraph, HTTP-client and SQLAlchemy integrations, which would report an error before the app handles it or put prompts and queries on spans, are off. With `SENTRY_TRACES_SAMPLE_RATE` above 0, spans are sent too, reduced to their name, ids, timing, status, operation and HTTP method, status and route.
- **What is scrubbed** (`app/error_reporting.py`: one `before_send` for events, one `before_send_span` for spans): request body, cookies, headers and query string, the exception message, log messages, local variables, source lines, absolute file paths, the hostname, breadcrumb data, user data, and every other span attribute (prompts, queries, URLs, file paths). The goal, evidence, emails and API keys you type never reach Sentry. Tests use a fake transport and never send.

## LangSmith tracing

Tracing is optional and **off by default**. The app's `LANGSMITH_TRACING` setting is the one switch (D19). The app reads it from your env file and from the process environment, and the process environment (your shell) wins.

- **Turn on:** set `LANGSMITH_TRACING=true` and `LANGSMITH_API_KEY` in your own env file (copy `.env.example`); `LANGSMITH_PROJECT` names the project (default `waystack`). Both the setting and the key are needed. Exporting `LANGSMITH_TRACING=true` and `LANGSMITH_API_KEY` in your shell does the same, and a value in the env file does not override it.
- **What is sent:** one run per AI call and its graph, with the prompts and answers, so **the goal text, follow-up answers, step and evidence text you type are sent to LangSmith**. Runs are tagged with the node, provider and model, and an outcome run says `ai` or `fallback` with the failure reason. API keys are never sent.
- **Turn off:** unset `LANGSMITH_TRACING` (or set it to `false`) **in your shell as well as in the env file**: an exported `LANGSMITH_TRACING=true` with a key keeps it on. What cannot turn tracing on: `LANGCHAIN_TRACING_V2`, a `LANGCHAIN_API_KEY`-only setup, and `LANGSMITH_TRACING=true` without a key the app can see. With the setting off, every AI call runs with LangChain's own tracing disabled, so none of these sends a run.

### Evaluating goal interpretation

`uv run python -m evals.goal_interpretation` runs the goal-interpretation graph over the versioned dataset `evals/goal_interpretation.v1.json` (invented goals with the expected goal template and skill ids) and prints a score: the mean of template accuracy and skill recall. With no model configured it scores the template fallback; with a model it scores the AI. With tracing on and a key set, it also uploads the dataset to LangSmith (once per version) and runs an experiment there. Tests run it with a fake model and a stubbed client.

## Before recording the demo

1. **Set `SESSION_SECRET`** in your own env file (any long random string; see `.env.example`). Without it the app uses a random key per server start, so after each restart the old session and its CSRF token are invalid and htmx actions reload the page.
2. **Seed the demo data:** `uv run python scripts/seed_demo.py --yes`. It resets the local `waystack-dev.db` to three invented developers (`@example.com`), so the screens start from a known state.
3. **Do one run with real keys:** an LLM provider key, plus `LANGSMITH_TRACING=true` and `LANGSMITH_API_KEY` (optionally `LANGSMITH_PROJECT`) in your env file. In LangSmith, check that the trace shows the project, the node, provider and model tags and the `ai` or `fallback` outcome, and that no run appears twice. Then turn tracing off as [LangSmith tracing](#langsmith-tracing) says, in your shell too, so the recording does not send your input.
4. **Show the AI failure path:** start the app with `AI_OUTAGE=true uv run fastapi dev app/main.py` (or set it in your env file). Every AI-backed screen then shows the "AI is unavailable" notice with the reason "AI switched off" and the fixed fallback, and the path keeps its found resources. Unset it afterwards to show the AI again.
5. **Try the GitHub import in a browser:** import, then click "Confirm selected" once, also after rejecting one row. No test drives the real htmx form path, so only a browser run proves it.
6. **Check the resource links:** `uv run pytest -m network`. The hand-written resource links are checked over the internet; the normal `uv run pytest` skips these tests.

## Agent setup (Claude Code)

The agent configuration lives in this repo: `CLAUDE.md`, `.claude/` (settings, hooks, rules, skills, subagents), `.githooks/` and `scripts/`. Redacted session logs are in `agent-logs/`.

After cloning, enable the git hooks:

```sh
git config core.hooksPath .githooks
git config pull.rebase false && git config pull.ff only
```
