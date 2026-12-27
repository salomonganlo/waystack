# Waystack

[![CI](../../actions/workflows/ci.yml/badge.svg)](../../actions/workflows/ci.yml)

**Learning paths into an unfamiliar stack, grounded in what you already know, your deadline and what the market asks for.**

Built in **Python** (FastAPI, SQLModel/Postgres + Alembic, LangChain + LangGraph, Jinja2 + HTMX + Tailwind CSS). [Run it locally](#run-it-locally) with one command and no keys. It began as a hackathon entry (the `v0.0.4` tag) and continues as a public product.

[Why](#why) · [How](#how) · [What](#what) · [Key choices and why](#key-choices-and-why) · [Scenarios](#scenarios) · [Stack](#stack) · [Run it locally](#run-it-locally) · [Tests and checks](#tests-and-checks) · [For developers](#for-developers)

## Why

A developer who moves into an unfamiliar stack (say, from frontend work to Python backends, or into AI engineering) rarely knows what to learn, in what order, or whether they are getting anywhere. Generic roadmaps ignore three things that decide whether the move works:

- **What they already know.** Years of JavaScript are not worth relearning, and they shorten the road to Next.js.
- **How long they have.** Someone between jobs has a runway. A path that ends after it is not a plan.
- **What the market asks for now.** The order of a path should follow the skills employers list in today's job posts, not only a fixed template.

Waystack compares where you are with where you want to go, turns the difference into a step-by-step path measured against your deadline, and keeps it up to date as you make progress or change your mind.

## How

### Product principles

| Principle | What it means on screen |
| --- | --- |
| **A deterministic core, AI on top** | Gap, path order, progress and runway are plain Python rules over the skill graph, the same with or without AI ([D7](.worklog/README.md#d7-build-the-deterministic-core-first-the-ai-layer-on-top)). |
| **AI adds value but never blocks** | The AI reads free-text goals, asks follow-up questions, writes steps for your goal, reviews evidence and reads job posts. When it fails, every screen still works with a standard result and a visible notice, "AI is unavailable right now — showing a standard result.", with the reason and "Retry AI" where it applies. |
| **Your deadline counts** | A runway ("6 months") becomes a learning deadline; steps that end after it are marked, never hidden, with the hours per week that would fit. |
| **Market evidence, not guesses** | For a role goal, recent remote job posts (found through Tavily) reorder the path by demand and suggest skills outside your goal. |
| **Only confirmed skills** | Nothing detected (GitHub import, market suggestions) enters your profile or gap until you confirm it. Your own rating wins over a suggestion unless you pick "Use suggested". |

### Engineering practice

Built solo with Claude Code as the coding agent. The practice is written down and enforced:

- **Issues before work.** Every change starts as a GitHub issue with acceptance criteria. Work is grouped into milestones and released one at a time: **v0.0.1** (the five capabilities), **v0.0.2** (the market-aware path: runway, domains, market, target companies, product needs), **v0.0.3** (demo-ready UX), **v0.0.4** (polish and hardening).
- **Parallel lanes, one claim.** Issues can run in parallel lanes by code area, each implementer in its own git worktree, with an `in-progress` label so no two agents take the same issue ([D42](.worklog/README.md#d42-parallel-issue-lanes-in-worktrees-with-an-in-progress-claim-for-the-v003-push)).
- **Test-first.** Each issue is built red, green, refactor; acceptance tests live in `tests/acceptance/test_cap_<capability>.py`.
- **An independent review gate.** A read-only `spec-reviewer` subagent checks every diff against its issue and runs tests, lint and types; then each acceptance criterion is checked live in a browser before the PR opens. I merge; the agent never does ([D9](.worklog/README.md#d9-work-issues-one-at-a-time-through-an-orchestrator-a-git-flow-and-an-independent-review-gate)).
- **Recorded decisions.** Choices that are hard to reverse are [decision records](docs/adr/), with the options weighed and why. The other choices are in the [decision log](.worklog/README.md).
- **CI with no secrets.** GitHub Actions runs every check on each pull request; the suite needs no key and no network ([D43](.worklog/README.md#d43-ci-github-actions-runs-every-check-on-pull-requests-and-pushes-with-no-secrets)).
- **Hooks, not hopes.** Claude Code hooks and git hooks block secrets, rewrites of history, edits to the historical records, agent access to the developer's own database, merge markers and a second Alembic head ([D1](.worklog/README.md#d1-python-only-stack-and-rules-enforced-by-agent-hooks-rather-than-only-by-instructions), [D34](.worklog/README.md#d34-three-databases-the-settings-default-is-the-developers-waystack-devdb-agents-set-waystack-agentdb-enforced-by-a-hook)).
- **Redacted session logs.** The sessions of the first days are in [`agent-logs/`](agent-logs/), redacted; the export stopped after the hackathon ([D66](.worklog/README.md#d66-session-logs-are-no-longer-exported)). A pre-commit scan still rejects any leak.

## What

### Available in v0.0.4

**1. Skill profile**
- Skills from the skill graph or custom ones (Rust, Elixir), each with a level (Beginner to Expert) and whole years of experience.
- Goal: a role, a project or a new stack; several roadmaps per developer, with switching.
- No sign-in: a picker over three invented demo developers (`@example.com`), or create your own profile.

**2. Gap analysis**
- Target skills from six goal templates, or from a goal in your own words read by the AI; parents in the skill graph are walked in.
- A gap table with current and target level, "missing" or "level up", and an "Already covered" list.
- Exclude, add (graph or custom skills) and undo; "Your adjustments" shows one entry per skill, the one in effect.
- "AI-assisted coding" is part of every path, capped at Beginner.

**3. Learning path**
- Ordered steps (parents first), each with hours, a checkpoint, resources and "why now".
- Path versions with a read-only history (previous and next links), and a skill map.
- Runway and learning deadline: a deadline line, late steps marked, the hours per week that would fit.

**4. Progress check**
- "Mark as done (self-reported)", or send evidence for an AI review; the next step opens.
- Every change makes a new path version with "What changed" (kept, added, dropped, and why).
- A click from an outdated page is refused with a clear message instead of corrupting progress.

**5. Agent feature**
- Free-text goal to skill graph skills; up to three follow-up questions; step text, pairing tips and checkpoints written for your goal; a summary of each re-plan; evidence review (a public link read by Tavily Extract).
- Choose your preferred model; a notice says when a backup model answered instead.
- Failure handling: every AI call has a fixed fallback and the visible "AI is unavailable" notice. `AI_OUTAGE=true` shows it on purpose.

**Extensions**
- **GitHub import:** skills suggested from a public account with their clues; "Keep mine" or "Use suggested" for a skill you already have.
- **Runway:** shows when it was set; after 30 days it asks "Is your runway still N months?" with a one-click confirm.
- **Domains:** the industries you know (fintech, healthtech…) and an optional target domain per roadmap.
- **Market demand:** a role path ordered by job-post demand, with suggested skills outside your goal.
- **Target companies:** up to five per roadmap, matched by name or by their job board address, with the skills their posts ask for.
- **Product needs:** for a project goal, the path starts with what the first working version needs.
- **Your data:** the "Your account" page downloads everything Waystack holds of you as one JSON file, or deletes it for good after a typed confirmation. On the hosted site it also signs you out in every browser.
- **Small comforts:** a header deadline chip, gap forms that work without JavaScript, and a leave-page prompt when you have typed answers you have not sent.

### Coming next

Waystack is moving from a local app to a public one, in this order:

- **v0.0.5, safe foundation:** accounts with private profiles, Postgres, a JSON API, a capped AI budget, and data download and deletion.
- **v0.0.6, new ways in:** a React + TypeScript website (started), and an MCP server so you can use Waystack from an assistant you already have.
- **v0.0.7, public launch:** hosting, backups, monitoring, a k6 load test and a security review ([requirements](docs/hosting-requirements.md)).
- **v0.0.8, CV import** beside GitHub: pasted text, LLM extraction with verbatim clues, and PDF upload.

The reasons are in the [decision records](docs/adr/).

## Key choices and why

These choices describe the app as it is today. The full reasoning, the options weighed and where I overruled the agent are in the [decision log](.worklog/README.md). The [decision records](docs/adr/) say what changes next: accounts, a JSON API with a React website, and Postgres (the default now; SQLite goes next).

| Choice | Why | Decision |
| --- | --- | --- |
| FastAPI with server-rendered Jinja2 + HTMX pages; rules enforced by hooks | One stack to build and run; hooks block mistakes instead of hoping the agent remembers. A React website will replace the pages ([ADR 0003](docs/adr/0003-json-api-with-react-and-mcp-clients.md)). | [D1](.worklog/README.md#d1-python-only-stack-and-rules-enforced-by-agent-hooks-rather-than-only-by-instructions) |
| Deterministic core first, AI layered on top | The fallback is the baseline by construction, so an LLM failure can never break a capability. | [D7](.worklog/README.md#d7-build-the-deterministic-core-first-the-ai-layer-on-top) |
| A fixed fallback and a visible notice at every AI touch; one `ChatModels.ask` owns the outage switch, the model walk and the fallback | Each AI touch is visible but bounded, so the app is complete without it; one place for the failure rules, so a new node cannot skip one. | [D6](.worklog/README.md#d6-agent-feature-llm-enriches-and-reviews-tavily-finds-and-reads-fixed-fallbacks-everywhere), D21 in the [decision log](.worklog/README.md) |
| AI text in its own request after the page, under one overall deadline | Pages stay fast and show the fallback at once; a passing outage heals on a later view; a slow model cannot eat the whole budget. | [D16](.worklog/README.md#d16-ai-step-text-resources-and-re-plan-summary-come-in-a-separate-request-after-the-plain-version-is-stored), [D17](.worklog/README.md#d17-one-overall-ai-deadline-per-request-in-a-context-variable-next-to-the-per-call-timeouts) |
| LangGraph nodes for goal, questions, step text, resources and evidence review | Each node is small with its own fixed fallback, so each AI touch is bounded. | [D6](.worklog/README.md#d6-agent-feature-llm-enriches-and-reviews-tavily-finds-and-reads-fixed-fallbacks-everywhere) |
| Deterministic path order in versioned roadmaps, with a diff | Order stays testable and identical with or without AI; the diff answers "what happens if the path changes" on screen. | [D5](.worklog/README.md#d5-deterministic-path-order-kept-in-versioned-roadmaps--one-roadmap-per-goal) |
| Runway stored as an end date, a buffer per roadmap, a deadline line that trims nothing | No employment status is stored; a date needs no daily bookkeeping; marking late steps keeps the developer in control. | [D28](.worklog/README.md#d28-runway-as-a-date-on-the-developer-a-per-roadmap-buffer-and-a-deadline-line-that-trims-nothing) |
| Market research from an allowlisted job-post search, stored as one snapshot per roadmap | A stored snapshot keeps re-plans free and offline; searches split by host group give wider coverage; company and date rules are deterministic and honest about what they drop. | [D30](.worklog/README.md#d30-market-snapshot-a-role-goal-ordered-by-job-post-counts-from-an-allowlisted-tavily-search) |
| **Tavily** for search and for reading links | `langchain-tavily` gives Search and Extract in the LangChain stack. Search takes the allowlisted hosts and a one-month window and returns the page text the LLM reads. Extract fetches a developer's link, so our server never requests arbitrary URLs. The key is optional: without it, search is a quiet "search is off" setting, not an error. | [D6](.worklog/README.md#d6-agent-feature-llm-enriches-and-reviews-tavily-finds-and-reads-fixed-fallbacks-everywhere), [D30](.worklog/README.md#d30-market-snapshot-a-role-goal-ordered-by-job-post-counts-from-an-allowlisted-tavily-search), [D39](.worklog/README.md#d39-target-companies-searched-by-name-on-the-ats-hosts-keyword-counted-apart-from-the-market-their-domain-typed-by-the-developer) |
| GitHub import from a public username; detected skills live only in the page until confirmed; "Keep mine" by default | No OAuth app or secret to manage; suggestions are never facts, so there is nothing to clean up or leak; the developer's own rating wins. | [D3 + D13](.worklog/README.md#d3--d13-onboarding-from-a-public-github-username-detected-skills-kept-only-in-the-page-optional-token-self-rated-levels-no-sign-in), [D44](.worklog/README.md#d44-importing-a-skill-already-in-the-profile-keep-mine-by-default-source--who-first-added-it) |
| Alembic migrations that run on Postgres and SQLite, applied at startup | One history for both databases while SQLite is phased out ([ADR 0004](docs/adr/0004-postgres-on-a-shared-server.md)); batch mode makes column changes work on SQLite; every database reaches head through the same code path, so nobody can forget the step. | [D10 + D11 + D12](.worklog/README.md#d10--d11--d12-tailwind-css-through-its-standalone-cli-binary-from-a-python-dev-dependency-compiled-css-committed-alembic-migrations-in-batch-mode-run-by-the-app-at-startup) |
| HTMX + Tailwind through its standalone CLI | The pages need no Node; the compiled CSS is committed, so running the app needs no build tool. | [D10 + D11 + D12](.worklog/README.md#d10--d11--d12-tailwind-css-through-its-standalone-cli-binary-from-a-python-dev-dependency-compiled-css-committed-alembic-migrations-in-batch-mode-run-by-the-app-at-startup) |
| Model choice: Anthropic Claude by default, other providers and backups by configuration, a preferred model per developer | The developer picks who answers first; a separate notice keeps "a backup model answered" apart from "the fixed fallback answered". | [D6](.worklog/README.md#d6-agent-feature-llm-enriches-and-reviews-tavily-finds-and-reads-fixed-fallbacks-everywhere), [D23 + D25 + D26](.worklog/README.md#d23--d25--d26-the-developers-preferred-model-and-a-model-switch-notice-kept-per-request-and-flashed-across-the-free-text-redirect) |
| Developer-written text enters prompts delimited as untrusted data | Evidence, linked pages and job posts cannot steer the reviewer. | [D32](.worklog/README.md#d32-one-labelled-delimiter-helper-wraps-every-developer-written-block-in-the-review-prompt) |

## Scenarios

Each main scenario has an interaction diagram (browser, route, domain, agent, LLM, Tavily, database) in [docs/scenarios.md](docs/scenarios.md), and click-by-click checks in the [manual test guide](docs/testing/manual-test-guide.md).

| Scenario | What it shows | Diagram |
| --- | --- | --- |
| Profile and GitHub import | detected skills with clues, Keep mine or Use suggested, nothing stored until confirmed | [1](docs/scenarios.md#1-profile-and-github-import) |
| Goal to gap analysis | template or free-text goal, the gap from the skill graph, adjustments | [2](docs/scenarios.md#2-goal-to-gap-analysis) |
| Learning path and runway check | deterministic order, learning deadline, old runway confirm | [3](docs/scenarios.md#3-learning-path-and-runway-check) |
| Progress check | step done, next step, a new version with a diff, an outdated click refused | [4](docs/scenarios.md#4-progress-check-step-done-path-change) |
| Agent feature, happy path | step text, resources and summary after the page | [5](docs/scenarios.md#5-agent-feature-happy-path) |
| LLM failure | model walk, fixed fallback, visible notice, Retry AI | [6](docs/scenarios.md#6-llm-failure-fallback-and-notice) |
| Market and target companies | Tavily search, LLM or keyword counting, snapshot, re-plan | [7](docs/scenarios.md#7-market-snapshot-and-target-companies) |
| Follow-up questions and evidence review | AI questions, Tavily Extract, verdict or self-report | [8](docs/scenarios.md#8-follow-up-questions-and-evidence-review) |

## Stack

**Today:** Python with FastAPI, SQLModel on Postgres (or, for one more release, SQLite) with Alembic migrations, LangChain + LangGraph (LangSmith tracing optional), and Jinja2 + HTMX templates styled with Tailwind CSS (compiled by the standalone Tailwind CLI, no Node).

**Being built:** a JSON API under `/api/v1/`, documented at `/docs`. It covers the skill profile and its settings, the GitHub import, goal templates and free-text goals with their follow-up questions, switching roadmaps, the gap and your changes to it, market demand and target companies, product needs, learning paths with their AI text, and progress with AI-reviewed evidence so far; see [JSON API](#json-api).

**Hosted mode, not public yet:** accounts, with sign-in through a self-hosted Logto (GitHub, Google, or email and password).

**Started:** a React + TypeScript website in [`frontend/`](frontend/README.md), which the app serves at `/app`. It has the profile picker, the skill profile with its settings, the GitHub import and the goals, the skill map, the roadmap with its gap, path, progress and market, your account, and the hosted site's sign-in. The HTMX pages stay the main ones for now.

**MCP server:** Waystack from an assistant such as Claude Code, on your own machine; see [Use it from an assistant](#use-it-from-an-assistant-mcp). The hosted one, with sign-in, is built but not public yet.

## Run it locally

You need [uv](https://docs.astral.sh/uv/) (it installs Python 3.12+ and the dependencies), `make`, [Node.js](https://nodejs.org/) 24 for the new website, and [Docker](https://docs.docker.com/get-started/get-docker/) running, for the Postgres database.

```sh
make dev
```

This installs the dependencies, sets the repo's git hooks (local config only), checks your environment, builds the CSS, starts a local Postgres in Docker, **resets** its database `waystack_dev` to the demo data, and starts the app on <http://127.0.0.1:8000>, and the new website, still incomplete, on <http://127.0.0.1:5173/app/>. Pick one of the three invented demo developers (`@example.com`) and go.

- Next time, to keep your data: `make db`, then `uv run fastapi dev app/main.py` (the app migrates its database at startup). `make seed` resets the demo data again; `make db-down` stops Postgres and keeps its data.
- **No Docker?** For one more release, a SQLite file works too: `DATABASE_URL=sqlite:///waystack-dev.db make dev`, or put that setting in your `.env`. `make dev` fills a new file with the demo data and leaves an existing one as it is.
- **You ran Waystack before?** Your earlier data is still in `waystack-dev.db`; the app never touches that file unless you ask it to. To keep using it, set `DATABASE_URL=sqlite:///waystack-dev.db` in your `.env` and start the app with `uv run fastapi dev app/main.py` (`make dev` keeps that file's data too; only `make seed` resets it). Its data is not copied to Postgres.
- **No Node?** Everything but the new website works without it: `make setup`, `make seed`, then `uv run fastapi dev app/main.py`. With Node, `make website` builds the website, and the app serves it at <http://127.0.0.1:8000/app>.
- `make help` lists every target.
- The app in Docker too: `make up` serves it, on a SQLite volume of its own, on <http://127.0.0.1:8000>; `make seed-docker` loads the demo data into it.

**Keys are optional.** With none, the app runs with the standard results. To turn features on, copy `.env.example` to `.env` (gitignored, never commit it) and set only what you use:

| Name | Turns on |
| --- | --- |
| `ANTHROPIC_API_KEY` | the AI (default provider) |
| `LLM_PROVIDER`, `LLM_MODEL`, `LLM_FALLBACKS` with `OPENAI_API_KEY`, `GOOGLE_API_KEY`, `OPENROUTER_API_KEY` or `OLLAMA_BASE_URL` | another model, or backup models tried in order |
| `LLM_DEADLINE_SECONDS`, `LLM_TIMEOUT_SECONDS`, `LLM_MAX_RETRIES` | how long one page waits for the AI in all (default 30 s; each step's text is its own call, side by side) and for each call (4 s, 2 retries); `(retries + 1) x timeout` must stay under the deadline |
| `LLM_MAX_OUTPUT_TOKENS` | the most tokens an older model can write (e.g. 4096), when it refuses every call because the app asks for more |
| `MAX_PATH_STEPS`, `MAX_ENRICHMENT_ATTEMPTS` | the limits on paid calls: how far added skills may grow a path (default 40 steps), and how often the AI is tried on one path version (5) |
| `SITE_BUDGET_YEAR_USD`, `SITE_BUDGET_MONTH_USD`, `SITE_BUDGET_DAY_USD`, `AI_ALLOWANCE_MONTH_USD`, `AI_ALLOWANCE_DAY_USD` | the most to spend on AI and search calls, for everyone and for each developer (no limit unless set); `uv run python scripts/ai_spending.py` prints what was spent today, this month and this year, with the percentage of each limit; the profile page shows a developer their share, and the log warns at 50, 80 and 100% of a site limit |
| `TAVILY_API_KEY` | job market search, target companies, step resources, reading evidence links |
| `GITHUB_TOKEN` | a higher GitHub rate limit for the import (it works without one); sent only to `https://api.github.com` |
| `SESSION_SECRET` | sessions that survive a restart |
| `LANGSMITH_TRACING`, `LANGSMITH_API_KEY` | LangSmith traces (they include the goal and evidence text you type) |
| `SENTRY_DSN` | Sentry error reports (unhandled errors only, scrubbed of request data and your input) |

`.env.example` explains every name and its default. `make check-env` checks your settings without printing any value.

**See the AI fail on purpose.** Start with `AI_OUTAGE=true uv run fastapi dev app/main.py`: every AI call fails at once and each AI-backed screen shows the "AI is unavailable" notice with its standard result.

**Local mode has no accounts:** anyone who can reach the app can open any profile. Keep it on `127.0.0.1`, as `fastapi dev` and `compose.yaml` do. The app answers only to the names `localhost`, `127.0.0.1` and `[::1]`, on any port; any other name gets "Invalid host header". `APP_MODE=hosted` is for the future public site: everyone signs in, and the app lists every missing or unsafe setting and refuses to start ([requirements](docs/hosting-requirements.md)).

## JSON API

Start the app and open <http://127.0.0.1:8000/docs>. The API uses the pages' session: choose a developer on the home page first (or with `PUT /api/v1/session/developer`), or every other route answers 401. A write also needs the session's token in the `X-CSRF-Token` header; `GET /api/v1/session` gives it. To try a write in `/docs`, copy its `csrf_token` into **Authorize** › *csrf-token*. Every error is an `application/problem+json` document ([RFC 9457](https://www.rfc-editor.org/rfc/rfc9457)): tell them apart by `type`. The one exception: a request under a host name the app does not answer to gets a plain-text 400. No other website may call the API from a browser.

When an AI or search call fails, the answer is still a success with the standard result, and `ai_unavailable` says why. The one exception: a free-text goal that no goal template is close to cannot be replaced by a standard result, so it gets a 422, `goal-template-needed`, that asks to choose a template. `model_switch` says when another model than your preferred one answered.

## Use it from an assistant (MCP)

An assistant on your machine can read your roadmaps, skill profile, gap, learning path and next step, and record a step as done. For Claude Code, with the full path of your clone:

```sh
claude mcp add --transport stdio waystack -- uv run --directory /full/path/to/waystack python -m app.mcp
```

Run it in the project where you want Waystack, or add `--scope user` before `waystack` to have it in all of them. Then `/mcp` in Claude Code shows it as connected; ask "What is my next step in Waystack?".

- It uses the same database as the app (`make db` first, or your `DATABASE_URL`), whether or not the app runs. Starting it upgrades the database's schema, as starting the app does.
- **Several profiles?** Add `--profile "Maya Python"`, or the number of the profile, at the end of the command. Without it, the assistant answers with the list of profiles to choose from.
- A step completed this way is always recorded as self-reported, never as reviewed.
- The MCP server never calls the AI or a search, whatever keys you have set: your assistant does the thinking.
- To take it away: `claude mcp remove waystack`.

On the hosted site (not public yet), an assistant connects over the internet with your permission instead. "Your account" on the new website then lists each connected assistant, with its first and last use. "Remove access" ends its access from its next call on; to use it again, connect it again.

## Tests and checks

No network and no keys needed: the tests use fakes for the LLM, Tavily and GitHub.

```sh
make test                         # the whole pytest suite
make lint                         # ruff and pyright
make test-website                 # the new website: checks, unit and browser tests (Node 24, Chrome)
uv run pytest tests/acceptance    # acceptance tests, one file per capability and more
```

- [Manual test guide](docs/testing/manual-test-guide.md): every feature checked in a real browser, with the AI on and off, and a three-minute quick tour.
- **AI evaluation:** `uv run python -m evals.goal_interpretation` scores how well goals are turned into skills.

## For developers

- **Schema:** change `app/models.py`, then `uv run alembic revision --autogenerate -m "<change>"`, review the file, and `uv run alembic check`. Without a `DATABASE_URL`, these commands use your `waystack_dev`. Agents must always name their own database: the file `waystack-agent.db`, or `waystack_agent` on the local Postgres; a hook blocks the commands that would open yours.
- **Two databases for now** ([ADR 0004](docs/adr/0004-postgres-on-a-shared-server.md)): every change must work on Postgres and SQLite. `make test` uses SQLite files; `make test-postgres` runs the same suite on the Postgres of `make db`, in four processes.
- **Styles:** the compiled `app/static/css/app.css` is committed; after changing classes in `app/templates/`, run `make css` (or `uv run python scripts/build_css.py --watch`).
- **CI:** [`.github/workflows/ci.yml`](.github/workflows/ci.yml) runs on every pull request and push to `develop` and `main`: ruff, ruff format, pyright, the full pytest suite on SQLite and on Postgres (slow tests too; no network, no keys), one Alembic head with `upgrade head` and `check` on a throwaway SQLite file, the leak, skill ID and Node file checks, the guard hooks' self-test, and a CSS rebuild that must leave `app/static/css/app.css` unchanged. A job of its own checks, builds and tests the website, and fails when `frontend/openapi.json` is old.
- **Skill graph:** `skills.json` can change through a pull request, but an ID is never removed or given to another skill (`python3 scripts/check_skill_ids.py`).
- **API description:** after a change to `app/api/v1/`, run `make openapi` and commit `frontend/openapi.json`; the website's client is generated from it.
- **Node files** live in `frontend/` only (`python3 scripts/check_node_files.py`).
- **Agent setup:** the Claude Code configuration lives in `CLAUDE.md`, `.claude/` (rules, hooks, skills, and the `spec-reviewer`, `python-idiom-reviewer` and `submission-auditor` subagents), `.githooks/` and `scripts/`; redacted logs of the first sessions are in [`agent-logs/`](agent-logs/).
- **Further reading:** [decision records](docs/adr/), the [decision log](.worklog/README.md), [scenarios](docs/scenarios.md), [backlog](docs/backlog.md).
