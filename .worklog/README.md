# Work log
Record the decisions that shaped your solution, and why you made them. Pick real choices you had to weigh, not every small step. Judges and reviewers read this alongside your code, demo and agent files. Keep it short: a few lines per field is enough. Don't put your name or other personal details in this file.
## Linking decisions to your git history
Every decision must be traceable in your commits:

1. **Give each decision an ID**: `D1`, `D2`, `D3`, and so on, in the order you make them.
2. **Log it when you make it**, in the same commit as the first code that carries it out, or in an earlier one. Don't write the log at the end.
3. **Tag every commit that carries it out** with a trailer on the last line of the message, e.g. `Decision: D4` (one line per decision).

Don't squash, rebase or force-push your history, because that removes the link between this log and your code.

Check your links before you submit: `git log --grep="Decision: D4" --oneline` lists the commits for a decision; `git log --oneline -- .worklog/README.md` should show this file growing over the five days, not appearing in one commit at the end.
## About your build
|                                 |                                                                                      |
| ------------------------------- | ------------------------------------------------------------------------------------ |
| Stack you built in              | Python: FastAPI, SQLModel, LangChain, LangGraph, LangSmith                           |
| Interface (API, CLI, UI, other) | Server-rendered web UI: FastAPI + Jinja2 + HTMX (HTML fragments, no JSON API)        |
| Coding agent(s) and model(s)    | Claude Code with Claude Opus 5.5                                                     |
| LLM used in the agent feature   | Configurable: Ollama, OpenAI, Anthropic, Google Gemini or OpenRouter, with fallbacks |
| Extensions built, if any        | None yet                                                                             |
## Decisions
### D1. Python-only stack, and rules enforced by agent hooks rather than only by instructions
- **When:** day 1 · **Area:** agent setup, architecture
- **Context:** the challenge has many rules that are easy to break by accident (no secrets, no history rewrites, decision trailers, clean logs, assigned stack only). A coding agent forgets instructions over a long week.
- **Options considered:** rules written only in CLAUDE.md; CLAUDE.md plus Claude Code hooks, path-scoped rules, skills and git hooks; a Next.js frontend with a Python API vs. a Python-only app.
- **Choice:** Python only (FastAPI with Jinja2 + HTMX for the UI). Soft guidance in CLAUDE.md and `.claude/rules/`; hard enforcement in `.claude/hooks/` (secret, git-history and read-only guards, lint after edit, tests on stop) and `.githooks/` (leak scan, decision trailer check, fast-forward-only push).
- **Why:** a TypeScript frontend risks the "built in a different stack" rule and splits the idiomatic-code score. Hooks block mistakes instead of hoping the agent remembers. Trade-off: some setup time on day 1, and guards can block harmless commands.
- **Agent's role:** I asked the agent to map every rule to a mechanism, removed its Next.js option and asked for an independent audit subagent; the agent fixed the gaps the audit found (rebase on pull, the commit attribution line after the trailer, personal data in logs, a Stop hook that could loop) and narrowed its own secret guard after one false positive. For #48 I asked for the async-DB rule as a path-scoped rule plus a commit-time check; the agent chose a stdlib AST script (ruff's RUF029 is preview-only, and no ruff rule knows the session), stricter than asked: any session use in an `async def` except handing it to `run_in_threadpool`. The pre-commit hook and fast tests run it.
- **Commits:** `66dabe7`, `e660745`, `b071285`, `40e290d`
- **Looking back:** —
### D2. Export session logs automatically, redacted, inside the repo
- **When:** day 1 · **Area:** agent setup, tooling
- **Context:** session logs are part of the submission but must not contain paths, emails or account IDs, and a leak committed once cannot be removed without rewriting history.
- **Options considered:** copy and clean logs by hand at the end; a script run before submitting; hooks that export and redact on every session end and catch up on session start.
- **Choice:** SessionEnd and SessionStart hooks run `export_session_log.py`, which redacts with `scripts/redact_logs.py` into `agent-logs/<date>-<n>.jsonl`. A pre-commit scan rejects any leak before it becomes permanent.
- **Why:** logs stay current, and nothing personal reaches history. Personal values are read at runtime, never stored in the repo. Trade-off: redaction can also hide harmless text that matches a name.
- **Agent's role:** the agent wrote the pipeline; the audit subagent listed what plain path replacement misses (encoded project folders, temp paths, IDs in JSON fields), and the agent added those.
- **Commits:** `66dabe7`
- **Looking back:** —
### D3. Onboarding from a public GitHub username, self-rated levels, no sign-in
- **When:** day 1 · **Area:** interface, data
- **Context:** the skill profile should not start with a long questionnaire, but four days leave little room for OAuth, sign-in or assessments.
- **Options considered:** GitHub OAuth; public GitHub (and GitLab) username lookup; manual entry only. For levels: self-rating; an LLM quiz in the core; a 0–5 number. For users: no sign-in with a profile picker; email + password; single user.
- **Choice:** public GitHub username → *detected skills* with evidence (languages, topics, manifest files) that the developer confirms; manual entry always works. Self-rated Beginner–Expert plus years. No sign-in: a picker over invented demo profiles, multi-user data model.
- **Why:** no OAuth app or secret to manage, and the demo stays fast. Detected skills are suggestions, never facts. Trade-off: private work is invisible and levels are self-reported; a Skill IQ-style quiz is first in the backlog.
- **Agent's role:** in a grilling session the agent put each choice to me with a recommendation. I took its recommendations here and later dropped GitLab from the backlog. Later I asked for whole years of experience and chose the rule myself (0 stays 0, under 1 becomes 1, then partial years are dropped); the agent built it. I also caught that "About your build" called the interface a JSON API; every route renders HTML, so the agent corrected the row.
- **Commits:** `a63c9dc`, `f586727`, `8e828ab`, `970f1f7`, `c9bdbc5`, `c50e43b`
- **Looking back:** —
### D4. Goal templates plus a constrained LLM turn a goal into target skills; gap edits are stored
- **When:** day 1 · **Area:** data, agent setup
- **Context:** the skill graph has names and parents only: no roles, no levels, no prerequisites. Something must turn "AI engineer" or "build a RAG chatbot" into target skills.
- **Options considered:** LLM only; fixed goal templates only; templates plus an LLM for free-text goals. For gap edits: rewrite the target list; store adjustments (added / excluded) per roadmap.
- **Choice:** about six hand-written goal templates; free-text goals go to the LLM, which may only answer with graph ids (validated); if it fails, the closest template by keyword. Parents are added at Beginner by walking the graph; custom skills can be targets. Gap adjustments are stored and reapplied on every re-plan.
- **Why:** a deterministic baseline for tests and for LLM failure, and the LLM still handles open goals. Stored adjustments mean an excluded skill never comes back silently, and the path diff can say why it is gone.
- **Agent's role:** the agent proposed both designs and the edge-case rules (parent level, custom targets); I accepted them. Chosen alone (no human in the loop): for #5, the adjustment rules: an exclusion also drops the parents only that skill implied; new skills come after the goal's targets, never a parent after its child; the later of an add and an exclusion wins; only gap items can be excluded. For #10: a custom name matching a graph skill becomes that skill, a repeated skill keeps its first answer, keywords match whole words only ("api" is not in "rapid").
- **Commits:** `bc35835`, `edab7d4`, `1ed4980`, `e0a92e4`, `052df99`, `12ca4d0`, `4a475b2`, `d3bdeab`, `245bacd`, `b4834d9`, `5bad5b5`, `f9242f5`, `7f36bfe`, `5be6410`
- **Looking back:** —
### D5. Deterministic path order, kept in versioned roadmaps — one roadmap per goal
- **When:** day 1 · **Area:** architecture, data
- **Context:** the path must be ordered, show when a step is done and what comes next, and explain what happens when it changes.
- **Options considered:** one step per gap item in graph order; LLM-ordered themed modules; weekly modules. For changes: edit the path in place; rebuild it from scratch; a new path version with a diff.
- **Choice:** one step per gap item, parents first, then template priority; the LLM writes step text but never reorders. A re-plan makes a new path version and shows a diff (kept / added / dropped). Changing the goal opens a separate roadmap; the developer can switch back to any earlier one. Levels live in one shared profile.
- **Why:** ordering stays testable and identical with or without AI; the diff answers "what happens if the path changes" on screen. Trade-off: less "creative" paths, more tables.
- **Agent's role:** the agent recommended versions + diff; I extended it: a goal switch opens its own roadmap, so earlier ones stay reachable. Chosen alone (no human in the loop): #6: custom skills tie by creation order (the pure core has no names); "why now" names the nearest later step built on the skill; version 1 is rebuilt in place while no step is done; also fixed links, some from non-official sites (MDN, roadmap.sh) labelled "guide", and a DuckDuckGo search for custom skills; depth before name within one priority; total weeks rounded up once, so it can be below the sum of the steps' weeks; roadmaps made before the questions existed got 5 h/week and hands-on. #8: a profile change re-plans the active roadmap at once, others on their next view; done steps first; a done step stays while its skill is in the goal; diffs in a `path_change` table, with three reasons beyond the issue's ("still needed", "needed for your goal", "no longer in your goal"). #9: a template chosen again reopens its roadmap with the earlier answers, a free-text goal always opens a new one; a unique index per developer and template settles concurrent choices; the roadmap list and header read the last version and re-plan nothing.
- **Commits:** `1ed4980`, `e0a92e4`, `f9242f5`, `b2b640b`, `370c195`, `6daf0c7`, `d5c54a8`, `bedee59`, `980df86`, `365f167`, `0ab5b57`, `76f14c6`, `1cb56ba`, `70d45be`, `a463301`, `9a3b41a`, `2bbb879`, `3e356c4`, `8242b5a`, `77825e4`, `7eba663`, `69e423d`, `efbd3c0`, `ecf1ad3`, `0dc48a1`
- **Looking back:** —
### D6. Agent feature: LLM enriches and reviews, Tavily finds and reads, fixed fallbacks everywhere
- **When:** day 1 · **Area:** agent setup
- **Context:** the agent feature is scored on how it changes the experience and on how it behaves when the LLM call fails.
- **Options considered:** chat-style onboarding agent; at most 3 LLM follow-up questions as form fields. Step done by: self-report; per-step quiz; LLM review of evidence. For links in evidence: store only; fetch on our server; Tavily Extract. Provider: Anthropic, OpenAI, Gemini or local Ollama as primary.
- **Choice:** LangGraph nodes for goal interpretation, ≤3 follow-up questions, step text, resource search (Tavily) and evidence review (LLM, with a public link read by Tavily Extract). Every node has a fixed fallback and sets an "AI unavailable" notice; without AI a step can be self-reported and is marked so. Anthropic Claude as primary, others via the provider factory; a demo-only outage switch, off by default, makes all LLM and Tavily calls fail.
- **Why:** each AI touch is visible but bounded, so the app is complete without it. Tavily fetches links instead of our server, avoiding server-side requests to arbitrary URLs; extracted text is treated as untrusted data.
- **Agent's role:** the agent recommended storing links unread; I overruled it for Tavily Extract and picked Anthropic; the agent checked the Extract API in current docs. Chosen alone (no human in the loop): #10: a provider without its key leaves the chain (no key: every AI call falls back); OpenRouter via the OpenAI client; custom skills from an AI goal are roadmap targets, not gap adjustments; a fallback roadmap keeps the notice and its reason (error class and HTTP status, never the message). #11: questions reusing a fixed-question word (hours, week, date, format…) are dropped before the first three are kept; one invalid question fails the answer; skipped answers are not stored; the questions are a second goal-form step, templates included, from a plain async call, not a one-node graph; answers in a `roadmap_follow_up` table, not JSON, like targets. #13: `langchain-tavily`'s Extract tool, not the bare SDK; no Tavily key means "not read", not an error; evidence attempts kept by roadmap and skill, not step row, so they survive re-plans; a not-yet without a hint or over 300 characters is an AI failure; self-report stays on every pending step, as #7 shipped; the page cannot close its own delimiters; after #8, evidence for a done or replaced step gets 409 before any AI call, and a reviewed attempt is kept even if its completion loses a race. #37: a None structured answer (no tool call) fails inside the model chain, so the next model is tried, for every structured call, not only goals. #38: any provider build error leaves it out (class name logged only); Ollama gets its timeout via `client_kwargs` and no retries (it has none). I steered all five providers' packages into the runtime dependencies so they work without extra installs.
- **Commits:** `c6fa1a1`, `5be6410`, `0509898`, `2943798`, `c4db8e4`, `51dfc60`, `5c22eb4`, `06a5aac`, `3362f76`, `04bac15`, `10a9891`, `d6466e6`, `3c85b0c`, `ef58242`, `2cd5cec`, `4e15c61`, `1a5de2d`, `47a72d9`, `76f14c6`, `5a6ad7e`, `f695549`, `f9c66cd`, `f8522e6`, `f7eaa47`, `d052e31`
- **Looking back:** —
### D7. Build the deterministic core first, the AI layer on top
- **When:** day 1 · **Area:** process
- **Context:** four days, solo, five capabilities plus an agent feature that must survive failure.
- **Options considered:** deterministic core for all five capabilities first, AI on day 4; vertical slices, each capability with its AI part.
- **Choice:** days 1–3 build profile, gap, path and progress with no LLM; day 4 adds the agent layer; day 5 is extensions, demo and submission.
- **Why:** the fallback is the baseline by construction, so an LLM failure can never break a capability. Trade-off: the agent feature gets about one day of polish.
- **Agent's role:** the agent proposed the order; I accepted it.
- **Commits:** `7c17063`, `a63c9dc`, `f586727`, `aa90b9c`, `9fb6ea0`
- **Looking back:** —
### D8. Adopt a third-party agent skill set, adapted to the challenge rules
- **When:** day 1 · **Area:** agent setup, tooling
- **Context:** I installed an open-source set of 24 engineering skills (planning, TDD, review, debugging, domain modelling). Several were written for a different workflow: branches and worktrees, TypeScript examples, a `GLOSSARY.md`, `/tmp` files, direct commits.
- **Options considered:** install them as they are; drop them; keep them with deletions and project-specific edits.
- **Choice:** keep 21. Delete three that clash with core rules: parallel worktrees with resets, a setup wizard that writes `.env`, and a planner that pushes research branches. Rewrite `implement`, `prototype` and `tdd` for Python, pytest, Jinja2/HTMX and `/commit`. Everywhere: `CONTEXT.md` as the glossary, decisions logged here before any ADR, throwaway files in the session scratchpad, a retro that reads only redacted logs, and confirmation before any write to public GitHub issues.
- **Why:** the skills add useful process (grilling, TDD, bug diagnosis) without new code in the app. The rules stay enforced: every commit still goes through `/commit` and the hooks. Trade-off: local edits drift from upstream, so updating the skills later means merging by hand.
- **Agent's role:** I asked for a conflict review. The agent ran three read-only review subagents and proposed what to delete and what to adapt; I approved the whole plan. Along the way it found and fixed a stale unredacted session log, and a false positive in the email leak check.
- **Commits:** `1cb4c3b`
- **Looking back:** —
### D9. Work issues one at a time through an orchestrator, a git flow and an independent review gate
- **When:** day 1 · **Area:** agent setup, tooling
- **Context:** the MVP is split into GitHub issues. One long agent session that codes everything on `main` loses context, and an agent reviewing its own code misses what it misunderstood.
- **Options considered:** one agent commits straight to `main`; parallel worktrees, one per issue (dropped in D8); an orchestrator that runs one issue at a time on feature branches, with a separate reviewer before each PR.
- **Choice:** `/work-issues` orchestrates. `main` is production, `develop` integration; each issue gets `feature/N-slug` from `develop`. A subagent implements it test-first; a read-only `spec-reviewer` subagent checks the diff against the issue and runs tests, lint and types. Only a PASS (at most 2 fix rounds) opens a PR into `develop`. I merge; the agent never does. Blocked issues wait for their blockers to be merged. After each issue the orchestrator proposes follow-up tickets (high/medium/low) from the reports; only the ones I approve are created.
- **Why:** a fresh reviewer that did not write the code catches missed acceptance criteria; PRs give me a review point per capability. Trade-off: strictly serial and slower, and each subagent starts cold.
- **Agent's role:** at preflight the agent stopped on the untracked orchestrator and reviewer files; I chose to commit them to `main` before creating `develop`. I asked for ticket proposals and set their priorities (high: capabilities, demo, security, data loss, races, performance); the agent wrote them into the skill with two lessons from earlier runs (decision-ID clashes, closing issues merged into `develop`). After parallel PRs left two Alembic heads, stale branches and conflict markers, I named the guards (merge `develop` in before review and after each merge; hooks rejecting markers and a second head; a Stop hook that waits out a merge); the agent built them test-first and, finding no reliable sign of a subagent's red test, asks for `wip` marks. I dropped lowest-number-first: the orchestrator picks the ready issue it judges most important (score and demo, then what it unblocks, then the label) and says why. A review found git's own merge commits skip pre-commit and asked for `git merge --no-commit --no-ff` in both skills, a `pre-merge-commit` hook stopping automatic merges, a `post-merge` warning for `--no-verify`, and hooks that run on the system Python 3.9. I had the delegate note scoped to the main session. I set the model split: main agent and reviews on Opus 5.5, implementers on Sonnet 5.5; the user set that subagents commit and only the orchestrator pushes, after a PASS.
- **Commits:** `3dcee80`, `ae4edf4`, `6abe231`, `01281ab`, `5c4d7ee`, `4028159`, `433a30d`, `764b888`, `bb2f52b`, `2f42328`, `90956ea`, `de539a2`, `38ba5d2`, `8181d96`, `6546ea3`, `500a01a`, `35fc395`, `21a16d9`, `4feb763`, `13a533e`
- **Looking back:** —
### D10 + D12. Tailwind CSS through its standalone CLI (binary from a Python dev dependency, compiled CSS committed), and Alembic migrations in batch mode
- **When:** day 1 · **Area:** interface, data, tooling
- **Context:** the walking skeleton used Pico CSS from a CDN and `create_all` for the schema. More tables and columns are coming every ticket, and SQLite cannot alter most columns in place. D12 (same area, same day): someone has to fetch the Tailwind binary, and a fresh clone must render styled pages.
- **Options considered:** UI: Pico CSS; Tailwind via its browser Play CDN; Tailwind via its standalone CLI. Schema: `create_all` and recreate the DB; Alembic with plain operations; Alembic with `render_as_batch=True`. Binary: `pytailwindcss` dev dependency; our own download script; a manual download step in the README. CSS: commit the compiled file; build it in a setup step or at app start.
- **Choice:** Tailwind built by the standalone CLI (no Node, no npm). Alembic from now on, with `render_as_batch=True` in `context.configure()` so autogenerate writes batch operations that work on SQLite. `pytailwindcss` in the uv dev group; `scripts/build_css.py` pins Tailwind v4.3.5 and runs it (`--watch` for dev). The minified `app/static/css/app.css` is committed; a slow test rebuilds it and fails if the committed file is stale.
- **Why:** Tailwind gives a polished demo without hand-written CSS; the standalone CLI keeps the repo Python-only (D1), and the Play CDN is meant for development only. Batch mode copies and recreates the table on SQLite, so later column edits never fail. The package downloads the official binary and checks its SHA-256, so we write no download code and `uv sync` is the only setup; the committed CSS needs no network or binary to run the app or its fast tests. Trade-off: a CSS build step, a generated file in git to rebuild after template changes, and a migration for every schema change.
- **Agent's role:** I chose Tailwind and Alembic with batch mode. The agent checked the current docs, pointed out that Tailwind's usual install needs Node, and proposed the standalone CLI; it wrote the follow-up tickets (#16, #17). D12 was left to the agent, which checked the Tailwind v4 and `pytailwindcss` docs and chose. The user chose to merge D10 and D12 into one entry to make room in the worklog.
- **Commits:** `826c573`, `8fae482`, `93f25a5`, `8a2c9df`, `14d5ed0`, `07df19f`, `db2b8a4`, `3f1edf2`, `2c4d263`, `052df99`, `bbfbab2`, `3c8822c`, `4a475b2`, `b4834d9`, `5bad5b5`, `370c195`, `6daf0c7`, `5be6410`, `b44274f`
- **Looking back:** —
### D11. The app migrates its database to head at startup
- **When:** day 1 · **Area:** data, tooling
- **Context:** with Alembic (D10) the schema no longer appears by itself; someone has to run the migrations on each fresh DB, the dev DB and the test DB alike.
- **Options considered:** a documented `uv run alembic upgrade head` step before starting the app; the app's lifespan runs `command.upgrade(cfg, "head")` on its own engine connection.
- **Choice:** upgrade at startup, sharing the app's connection through `Config.attributes`; the CLI stays for authoring and inspecting revisions, with the DB URL from `Settings`.
- **Why:** a fresh clone and every test DB reach `head` through the same code path, and nobody can forget the step. Trade-off: a slower startup by a few ms and a risk with several app processes migrating at once (one process here).
- **Agent's role:** the issue allowed either; the agent chose startup on its own while implementing #16 (no human in the loop).
- **Commits:** `8a2c9df`, `07df19f`, `db2b8a4`, `3f1edf2`
- **Looking back:** commits 07df19f, db2b8a4 and 3f1edf2 carry `Decision: D11` by mistake (two branches picked the same ID in parallel); they belong to D12 (see D10 + D12). History is not rewritten.
### D13. GitHub import: detected skills live only in the page; a token is optional
- **When:** day 1 · **Area:** interface, data, architecture
- **Context:** issue #3 imports public GitHub evidence. Nothing but confirmed skills may be stored, and unauthenticated GitHub allows 60 API requests an hour.
- **Options considered:** detected skills stored in a table, in the session cookie, or only in the page with each confirm posting skill, level and years back. Contents: one API call per manifest; raw.githubusercontent.com. Rate limit: fail the import; keep the repos read so far. Token: never; optional setting.
- **Choice:** stateless page with confirm posting back. httpx client behind a `GitHubClient` Protocol (faked in tests); per repo, languages and a recursive tree from the API, manifest text from the raw host. Unreadable repos are left out with a notice. An optional `GITHUB_TOKEN` setting, sent to the API host only.
- **Why:** nothing to clean up or leak, and confirm is the same upsert as manual entry. About 61 API calls for 30 repos, so a partial import beats an error. Trade-off: a reload loses unconfirmed skills.
- **Agent's role:** the orchestrator left these choices to the agent (no human in the loop); it chose them while implementing #3.
- **Commits:** `970f1f7`, `c9bdbc5`
- **Looking back:** —
### D14. Unicode-safe custom skill names: a unique key column, insert-or-ignore, duplicates merged
- **When:** day 1 · **Area:** data
- **Context:** issue #18: custom skills were deduplicated with SQLite `lower()`, which folds ASCII only, so "Ärlang" and "ärlang" made two rows; graph and GitHub lookups used `casefold`.
- **Options considered:** race: look up then insert and catch `IntegrityError` in a savepoint; SQLite `INSERT … ON CONFLICT DO NOTHING` then select. Migration backfill: a frozen copy of the normalisation; the app's `skill_name_key`. Existing duplicates: fail the migration; merge them.
- **Choice:** `skill_name_key` (NFKC, casefold, spaces collapsed) for every name comparison; a unique `name_key` column; insert-or-ignore then select. The migration fills keys with `skill_name_key` and merges duplicates into the oldest row.
- **Why:** insert-or-ignore has no race window and no exception path; stored keys must equal what the app computes, so the migration uses the same function. Trade-off: a SQLite-only insert, and an offline `--sql` run fills ASCII-only keys.
- **Agent's role:** the orchestrator left these choices to the agent (no human in the loop); it chose them while implementing #18.
- **Commits:** `bbfbab2`, `3c8822c`
- **Looking back:** —
### D15. Progress races: the check goes inside the write, and SQLite waits instead of failing
- **When:** day 1 · **Area:** data, architecture
- **Context:** issue #7: a page view rebuilding version 1 could delete a step completed meanwhile (it checked "no step done" on rows read earlier), and two simultaneous writes might surface as a 500 `database is locked`.
- **Options considered:** both sides take a lock (`BEGIN IMMEDIATE` or an app lock); re-check inside the write, as compare-and-set statements. For locked writes: a retry loop around commits; SQLite's own busy timeout, set from settings. For #48 (the sync session on the event loop): an async driver (`aiosqlite`, `AsyncSession`); plain `def` routes plus `run_in_threadpool` around DB work.
- **Choice:** the rebuild deletes the old steps in one `DELETE … WHERE NOT EXISTS (a done step)` and drops the rebuild when nothing was deleted; the completion is an `UPDATE … WHERE status = <the status read>`, so a repeat or racing completion counts once. The engine gets an explicit busy timeout setting. The sync session stays off the event loop: a route with no `await` is a plain `def`; the four that await an LLM, Tavily or GitHub call do their DB work in sync helpers run with `run_in_threadpool`, and **never hold a write open across an `await`**. Buttons send one request per click (`hx-sync`, `hx-disabled-elt`).
- **Why:** each check and write is one statement, atomic in SQLite, with no lock to forget or hold across a request; whichever commits first wins and the other backs off. Every write transaction starts with its write, so the busy handler can always wait it out. Trade-off: a completion posted from a page whose steps were just replaced does nothing. A busy wait, or a write held during an AI call, on the event loop would stall every request; threads keep it to one, with no new driver.
- **Agent's role:** the orchestrator left these choices to the agent (no human in the loop); it chose them while implementing #7, after a review of PR #32 raised both races. For #8 it replaced the guarded delete (version 1 is no longer rebuilt) with a unique version number per roadmap: the first commit wins, and a view shows the winner's version. A completion writes only on top of the version it checked (re-read after its first write); otherwise, or for a step not in the latest version, it rolls back and answers 409. For #48 the agent took the issue's options (`def` routes, `run_in_threadpool`), not an async driver; I asked for the rule and a commit-time check (see D1).
- **Commits:** `b76c741`, `15a9535`, `06a5aac`, `bedee59`, `0ab5b57`, `5967e14`, `76f14c6`, `f695549`, `b071285`, `cc8bc5a`, `28565ce`
- **Looking back:** —
### D16. AI step text, resources and re-plan summary come in a separate request, after the plain version is stored
- **When:** day 2 · **Area:** architecture, agent setup
- **Context:** issue #12: the LLM writes step text and a re-plan summary, Tavily finds resources. Re-plans happen inside plain `def` routes (profile, gap, completion, page view); seconds of AI calls there would hold a threadpool thread and break "no write across a slow call" (D15).
- **Options considered:** enrich inline in each re-plan route, made `async`; store the deterministic version at once (template text, fallback doc links), then enrich it in an `async` HTMX request the path view fires on load.
- **Choice:** the second. Each step records whether its text and its resources are still to do, from the AI or a fallback kept for good; a version records its attempts, summary and notice reason. Only a malformed answer or a missing Tavily key (configuration) is final; a skipped tool call, timeout, provider error, bad key or outage leaves the part to do, and is never carried into the next version. The page asks by itself on a full view or before a first attempt, otherwise it offers "Retry AI". Helpers read and write in the threadpool around the calls; claiming the next attempt number decides which concurrent request stores. Step text, search (at most 4 at once) and summary are three parallel LangGraph nodes.
- **Why:** re-plan routes stay as they are and fast; the fallback is on screen at once, and a passing outage heals on a later view instead of pinning template text. Trade-off: text swaps in after the page; a carried AI "why now" can lag behind a reorder.
- **Agent's role:** the orchestrator set the constraint and both options and asked the agent to pick; the agent chose alone (no human in the loop), plus: a carried-over step is one with the same skill and levels; template text of a step not written by AI is refreshed on re-plan; a search with no http(s) result is final. Both reviews then asked that only unusable answers be final, with a retry and no loop; after review, the user agreed that a skipped tool call stays retryable; an overlong text is cut at a word instead of failing the answer; #35: the agent widened the non-official "guide" list past the issue's; review added C++ and single-vendor pages; rule: "official" only on the domain of the skill's owner (so MDN is a guide).
- **Commits:** `958fde4`, `570078d`, `1f95418`, `7b2e9b1`, `cf70f7f`, `385cf82`, `ad01f0b`, `99c2f3c`, `a435247`, `69f97d5`
- **Looking back:** —
### D17. One overall AI deadline per request, in a context variable, next to the per-call timeouts
- **When:** day 2 · **Area:** architecture, agent setup
- **Context:** issue #36: models and Tavily each have their own timeout, so a request with several AI calls (questions; evidence read then review; step text, search, summary) waited through them one after another.
- **Options considered:** lower every per-call timeout; wrap each caller's calls in its own `asyncio.timeout`; one deadline instant per request, opened by the entry function and honoured by the shared call seams.
- **Choice:** the third. `app/llm/deadline.py` keeps the instant in a `ContextVar`; the four entry functions open `overall_deadline(LLM_DEADLINE_SECONDS)` (default 15, 0-120 s). The model chain (retries and fallbacks inside) and each Tavily call stop at the earlier of it and their own timeout. Expiry is a transient `TimeoutError` ("timed out"). Per-call defaults: LLM 4 s, Tavily 5 s; settings reject `(LLM_MAX_RETRIES + 1) x LLM_TIMEOUT_SECONDS` or a Tavily timeout not shorter than the deadline (SDKs retry a timeout), so a fallback gets a turn. A link read gets at most half of what is left. Each request starts afresh; no DB connection is held meanwhile.
- **Why:** one seam, no copy per caller, no parameter through the graphs. Without the rebalance a per-call timeout longer than the deadline never fires: the first slow model would eat the budget and no fallback would run. Trade-off: the deadline starts at the AI work, not the request's first byte.
- **Agent's role:** the orchestrator gave the issue and the constraints (one shared seam, no real waiting in tests); the agent chose the design alone. Both reviews then asked to rebalance the defaults and cap the link read; the agent applied that.
- **Commits:** `6c9c0e2`, `b09e196`, `9552753`
- **Looking back:** —
### D18. CSRF protection: an in-house per-session token, not a library
- **When:** day 2 · **Area:** architecture, interface
- **Context:** issue #21: the session cookie is only SameSite=Lax, so every POST, PUT and DELETE needs a token, including the first developer created with no session.
- **Options considered:** `fastapi-csrf-protect` (double-submit cookie with its own secret, config and second cookie); `starlette-csrf` or similar middleware; a token in the signed session checked by an app-wide dependency (about 40 lines).
- **Choice:** the third. `app/csrf.py` keeps a random token in the session, issued when a page renders; `verify_csrf` is an app-wide `async` dependency that compares it (constant time) with the `X-CSRF-Token` header or, for a form body, the `csrf_token` field and answers 403 (with `HX-Refresh` for htmx, so the page reloads with a fresh token). The layout sets `hx-headers` on `<body>` once; plain forms carry a hidden field.
- **Why:** the session is already signed and per-visitor, so a second cookie and secret add nothing; a dependency on `FastAPI(...)` covers routes added later, does no DB work, and declares no body, so a JSON route still works. Trade-off: the token is never rotated within a session; a new plain form needs its hidden field, which a test checks only on the main pages.
- **Agent's role:** the orchestrator asked for the library-versus-in-house look-up and the choice; the agent chose alone after reading the htmx and library docs. A GET of a roadmap still re-plans (D5): its test says GETs never act on input and add only derived state; the orchestrator raises that wording with the user.
- **Commits:** `3ca13fa`, `0a7c3e1`
- **Looking back:** —
### D19. LangSmith: the app setting is the one tracing switch; shell variables are neutralised
- **When:** day 2 · **Area:** tooling, agent setup
- **Context:** issue #41: `LANGSMITH_TRACING` or `LANGCHAIN_TRACING_V2` exported in the shell trace every run, whatever the app setting says; traces carry the goal text.
- **Options considered:** detect the variables at startup and log a warning; neutralise them with `langsmith.tracing_context(enabled=False)` around every AI entry.
- **Choice:** the second: each AI entry runs in `ChatModels.tracing_scope()`; the scope switches LangChain tracing on, to the configured client and project, only when the setting and a key are set, and off otherwise (no second tracer, so no run is sent twice), and leaves an already-traced parent run alone (eval experiments). Runs carry node, provider, model, outcome and failure reason, never keys. An eval script (`evals/`) runs the goal graph over a versioned dataset, offline with a fake model.
- **Why:** a warning still sends the goal text; one scope needs no startup check. Trade-offs: the setting is read from the env file and the shell, and the shell wins, so `LANGSMITH_TRACING=true` plus a key exported there turns it on; only `LANGCHAIN_TRACING_V2`, a `LANGCHAIN_API_KEY` alone, or the switch without a key are neutralised.
- **Agent's role:** the orchestrator gave the issue; the agent chose both alone, with no human in the loop.
- **Commits:** `a7db6ad`, `ae41cd1`, `cdca777`, `e1c3b58`
- **Looking back:** —

### D20. Roadmap module behind one interface: a bound class, refusals as values, a commit per write method
- **When:** day 3 · **Area:** architecture, testing
- **Context:** issue #85: re-plan, completion and activation rules (stale `based_on`, the unique version-number race, rollback) sat in `app/api/roadmaps.py` and `progress.py`, imported by ten modules, and could only be tested over HTTP.
- **Options considered:** keep router helpers; module functions taking `(session, graph, developer)`; a class `Roadmaps(session, graph, developer)` bound to one developer. Refusals as message strings or exceptions; as a `Refusal` value. Callers commit, or each write method commits itself (with an entry assert on `session.new`/`session.dirty`). Tests only over HTTP; or also against the interface.
- **Choice:** `app/roadmaps.py`: the bound class, provided by a `get_roadmaps` dependency; `can_complete`/`complete` return `Refusal | None` (wording and 409 stay in the routes); each write method (`complete`, `activate`, `replan_active`, `current_path` when it re-plans) is one transaction it commits, and asserts a clean session on entry. Acceptance tests stay; `tests/unit/test_roadmaps.py` tests the interface on real SQLite. `render_gap_view` takes `roadmaps`; a view still re-plans (D5). Goal opening stays in its routers.
- **Why:** one place for the D15 race rules, testable without HTTP; the route no longer threads three arguments; the module holds no UI copy. Trade-off: callers must commit their own writes first, and the assert fails loudly when they do not.
- **Agent's role:** the user chose each point in a grilling session: scope without goal opening; bound class over module functions; refusals as values; commit per method with an entry assert; tests kept at acceptance level plus new module tests; `render_gap_view` only re-parameterised, re-plan on view kept per D5. The agent implemented it test-first with no further confirmation.
- **Commits:** `f449e48`, `104fb1c`, `cbca085`
- **Looking back:** —
