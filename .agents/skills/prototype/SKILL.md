---
name: prototype
description: Build a throwaway prototype to answer a design question. Use when the user wants to sanity-check whether a state model or logic feels right, or explore what a UI should look like.
---

# Prototype

A prototype is **throwaway code that answers a question**. The question decides the shape.

## Pick a shape

Identify which question is being answered, using the user's prompt, the surrounding code, or by asking if the user is around:

- **"Does this logic / state model feel right?"** → [LOGIC.md](LOGIC.md). Build a single pure Python module (a dataclass state machine plus a small terminal loop) that pushes the state model through cases that are hard to reason about on paper, with scripted scenarios anyone can run and watch.
- **"What should this look like?"** → [UI.md](UI.md). Generate several radically different React components on a single page of the website, switchable via a `?variant=` query param and a floating bottom bar.

The two shapes produce very different artifacts, so getting this wrong wastes the whole prototype. If the question is genuinely ambiguous and the user isn't reachable, default to whichever shape better matches the surrounding code (a module under `app/` → logic; a page or component → UI) and state the assumption at the top of the prototype.

## Rules that apply to both

1. **Throwaway from day one, and clearly marked as such.** A logic prototype lives in the session scratchpad, outside the repo. A UI prototype that needs the running app goes in the repo only as clearly-marked files (`prototype` in every filename, a `PROTOTYPE: delete before /commit` comment at the top), and those files are deleted before any `/commit`. Follow the layout of routes and pages the app already uses; don't invent a new top-level structure.
2. **Trivial to run.** One command, no thinking required: `uv run python <path>` for a logic prototype, `make dev` and a URL for a UI prototype (agents: `uv run fastapi dev app/main.py` with their own `DATABASE_URL`, and `npm --prefix frontend run dev`).
3. **No persistence by default.** State lives in memory. Persistence is the thing the prototype is _checking_, not something it should depend on. If the question explicitly involves the database, use a scratch SQLite file in the scratchpad with a clear "PROTOTYPE, wipe me" name, never the app's DB.
4. **Skip the polish.** No tests, no error handling beyond what makes the prototype _runnable_, no abstractions. The point is to learn something fast.
5. **Surface the state.** After every action (logic) or on every variant switch (UI), print or render the full relevant state so the user can see what changed.
6. **Capture the answer, not the prototype.** The prototype is never committed and never gets a branch. Fold the validated decision into the real code (test-first, through the normal workflow). If the verdict settles a real choice between options, record it: as an ADR in `docs/adr/` when it earns one (`domain-modeling` skill), else in the issue or pull request. Give the question, the options tried, the winner and why, and mention the prototype in one line ("checked with a throwaway prototype of X").
