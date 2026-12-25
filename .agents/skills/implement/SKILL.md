---
name: implement
description: "Implement a piece of work based on a spec or set of tickets."
disable-model-invocation: true
---

Implement the work described by the user in the spec or tickets.

The work can come from a spec or ticket the user gives you, a GitHub issue (fetch it with `gh issue view <n>`), or an ADR in `docs/adr/`. State its title before starting. If the reference is ambiguous, ask.

Call the Skill tool with "tdd" where possible, at pre-agreed seams.

Run `uv run pyright` regularly, single test files regularly (`uv run pytest <file>`), and the full suite (`uv run pytest`) plus `uv run ruff check` once at the end.

Once done, if the work carries out a choice that earns an ADR and has none yet, record it first through the Skill tool "domain-modeling". Then commit with the Skill tool "commit" only; never run `git commit` directly.

Then call the Skill tool with "code-review" to review the work. Commit any fixes as a new commit, again through the "commit" skill.
