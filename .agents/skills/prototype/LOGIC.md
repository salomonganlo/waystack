# Logic Prototype

A single, self-contained Python file that lets anyone drive a state model from the terminal. Use this when the question is about **business logic, state transitions, or data shape**: the kind of thing that looks reasonable on paper but only feels wrong once you push it through real cases.

Because it's one file run with one command, you can hand it to anyone on the team and let them feel the model for themselves. So its output speaks the domain's language (the terms in `CONTEXT.md`), not the code's.

## When this is the right shape

- "I'm not sure if this state machine handles the edge case where X then Y." (e.g. a learning path changes while a step is in progress)
- "Does this data model actually let me represent the case where..."
- "I want to feel out what the API should look like before writing it."
- Anything where someone wants to **trigger actions and watch state change**.

If the question is "what should this look like," this is the wrong shape. Use [UI.md](UI.md).

## Process

### 1. State the question

Before writing code, write down what state model and what question you're prototyping. One paragraph, in the module docstring and printed when the script starts. A logic prototype that answers the wrong question is pure waste, so make the question explicit so it can be checked later, whether the user is watching now or returning to it AFK.

### 2. Isolate the logic in a portable section

Put the actual logic (the bit that's answering the question) at the top of the file as a small, pure section that could be lifted out and dropped into `app/` later. The runner below it is throwaway; this section isn't.

The right shape depends on the question:

- **A pure reducer**: `def apply(state: State, action: Action) -> State`, with frozen dataclasses. Good when actions are discrete events and state is a single value.
- **A state machine**: explicit states (an `Enum`) and transitions. Good when "which actions are even legal right now" is part of the question.
- **A small set of pure functions** over a plain dataclass. Good when there's no implicit current state, just transformations.
- **A class with a clear method surface** when the logic genuinely owns ongoing internal state.

Pick whichever shape best fits the question being asked, *not* whichever is easiest to wire to a loop. Keep it pure: no `print`, no `input`, no I/O inside it. The runner calls into it; nothing flows the other direction. This is what makes the prototype useful past its own lifetime: once the question's answered, the validated reducer / machine / function set lifts into the real module on its own.

### 3. Build the runner

Standard library only, everything in the one file, saved in the session scratchpad, run with `uv run python <path>`. No FastAPI, no database, no LLM call.

Write the output for someone who doesn't read the code. Every label is in **domain language**: actions and state read like the business, not the reducer. Explain in plain words what's happening.

Lay it out top to bottom:

1. **Title and one-line explanation** of what this prototype lets you explore (the question from step 1).
2. **Current state**: the full relevant state, printed as labelled fields (not a raw `repr`), re-printed after every action so the change is visible. Where it helps, call out what just changed.
3. **Free play**: a small REPL loop listing one numbered action per line, always available, so anyone can poke at the model in any order. Each choice applies its action and re-prints the state. Illegal actions print why they were refused.
4. **Guided scenarios**: a set of named scenarios, chosen from the same menu (or with `--scenario <name>`). Each starts with a short plain-language description (the situation it sets up and what to watch for), resets to a known initial state so it runs the same way every time, then applies its ordered actions one at a time (press Enter for the next step), printing the state after each.

Choose scenarios that demonstrate the awkward cases, the ones hard to reason about on paper: the happy path, a tricky edge case, an attempt at something that should be illegal.

Keep the output clean and restrained: aligned fields, blank lines between steps. No colours or gimmicks beyond what helps read the state.

### 4. Hand it over

Give the user the command (with the full scratchpad path), or run a scenario for them. The interesting moments are when they say "wait, that shouldn't be possible" or "huh, I assumed X would be different"; those are the bugs in the _idea_, which is the whole point. If they want new actions or a new scenario, add them. Prototypes evolve.

### 5. Capture the answer

Once the prototype has answered its question, capture the answer the way the [SKILL](SKILL.md) describes. The logic-specific mapping: the validated reducer / machine / function set is rewritten test-first into the real module under `app/` (the decision, absorbed); the runner stays in the scratchpad and is never committed. If the verdict settles a real choice, record it as the SKILL says.

## Anti-patterns

- **Don't add tests.** A prototype that needs tests is no longer a prototype.
- **Don't wire it to the real database or the LLM.** Use in-memory state unless the question is specifically about persistence.
- **Don't generalise.** No "what if we wanted to support X later." The prototype answers one question.
- **Don't blur the logic and the runner together.** If the pure section calls `print`, `input`, or touches I/O, it's no longer liftable. Keep the runner as a thin shell over pure logic.
- **Don't reach for a framework or a server.** One file, one `uv run python` command.
- **Don't put the prototype in the repo.** The runner is optimised for being driven by hand. The logic behind it is the bit worth keeping, and it comes back as real, tested code.
