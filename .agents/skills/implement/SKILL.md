---
name: implement
description: "Implement a piece of work based on a spec or set of tickets."
disable-model-invocation: true
---

Implement the work described by the user in the spec or tickets.

The work can come from a spec or ticket the user gives you, a GitHub issue (fetch it with `gh issue view <n>`), or a `Dn` entry in `.worklog/README.md`. State its title before starting. If the reference is ambiguous, ask.

Call the Skill tool with "tdd" where possible, at pre-agreed seams.

Run `uv run pyright` regularly, single test files regularly (`uv run pytest <file>`), and the full suite (`uv run pytest`) plus `uv run ruff check` once at the end.

Once done, if the work carries out a real choice between options that is not logged yet, call the Skill tool with "decision" first. Then commit with the Skill tool "commit" only; never run `git commit` directly.

Then call the Skill tool with "code-review" to review the work. Commit any fixes as a new commit, again through the "commit" skill.
