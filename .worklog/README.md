# Work log

Record the decisions that shaped your solution, and why you made them. Pick real choices you had to weigh, not every small step. Judges and reviewers read this alongside your code, demo and agent files.

Keep it short: a few lines per field is enough. Don't put your name or other personal details in this file.

## Linking decisions to your git history

Every decision must be traceable in your commits. Follow these three rules:

1. **Give each decision an ID**: `D1`, `D2`, `D3`, and so on, in the order you make them.
2. **Log it when you make it.** Add the entry to this file in the same commit as the first code that carries the decision out, or in an earlier commit. Don't write the log at the end.
3. **Tag every commit that carries the decision out** with a trailer on the last line of the commit message:

   ```
   Add retry wrapper for outbound HTTP calls

   Decision: D4
   ```

   A commit that carries out more than one decision gets one trailer line per decision.

Don't squash, rebase or force-push your history, because that removes the link between this log and your code.

Check your links before you submit:

```
git log --grep="Decision: D4" --oneline
git log --oneline -- .worklog/README.md
```

The first command should list the commits for that decision. The second should show this file growing over the five days, not appearing in one commit at the end.

## About your build

|                                 |                                                                                      |
| ------------------------------- | ------------------------------------------------------------------------------------ |
| Stack you built in              | Python: FastAPI, SQLModel, LangChain, LangGraph, LangSmith                           |
| Interface (API, CLI, UI, other) | Web UI (Jinja2 + HTMX) on top of a JSON API                                          |
| Coding agent(s) and model(s)    | Claude Code with Claude Opus 5.5                                                     |
| LLM used in the agent feature   | Configurable: Ollama, OpenAI, Anthropic, Google Gemini or OpenRouter, with fallbacks |
| Extensions built, if any        | None yet                                                                             |

## Decisions

### D1. Python-only stack, and rules enforced by agent hooks rather than only by instructions

- **When:** day 1
- **Area:** agent setup, architecture
- **Context:** the challenge has many rules that are easy to break by accident (no secrets, no history rewrites, decision trailers, clean logs, assigned stack only). A coding agent forgets instructions over a long week.
- **Options considered:** rules written only in CLAUDE.md; CLAUDE.md plus Claude Code hooks, path-scoped rules, skills and git hooks; a Next.js frontend with a Python API vs. a Python-only app.
- **Choice:** Python only (FastAPI with Jinja2 + HTMX for the UI). Soft guidance in CLAUDE.md and `.claude/rules/`; hard enforcement in `.claude/hooks/` (secret, git-history and read-only guards, lint after edit, tests on stop) and `.githooks/` (leak scan, decision trailer check, fast-forward-only push).
- **Why:** a TypeScript frontend risks the "built in a different stack" rule and splits the idiomatic-code score. Hooks block mistakes instead of hoping the agent remembers. Trade-off: some setup time on day 1, and guards can block harmless commands.
- **Agent's role:** I asked the agent to map every rule to a mechanism. I removed its Next.js option and asked for an independent audit subagent; the audit found gaps (rebase on pull, the commit attribution line after the trailer, personal data in logs, a Stop hook that could loop) that the agent then fixed. Its own secret guard blocked it once on a false positive, which it narrowed.
- **Commits:** filled in the next commit
- **Looking back:** —

### D2. Export session logs automatically, redacted, inside the repo

- **When:** day 1
- **Area:** agent setup, tooling
- **Context:** session logs are part of the submission but must not contain paths, emails or account IDs, and a leak committed once cannot be removed without rewriting history.
- **Options considered:** copy and clean logs by hand at the end; a script run before submitting; hooks that export and redact on every session end and catch up on session start.
- **Choice:** SessionEnd and SessionStart hooks run `export_session_log.py`, which redacts with `scripts/redact_logs.py` into `agent-logs/<date>-<n>.jsonl`. A pre-commit scan rejects any leak before it becomes permanent.
- **Why:** logs stay current, and nothing personal reaches history. Personal values are read at runtime, never stored in the repo. Trade-off: redaction can also hide harmless text that matches a name.
- **Agent's role:** the agent wrote the pipeline; the audit subagent listed what plain path replacement misses (encoded project folders, temp paths, IDs in JSON fields), and the agent added those.
- **Commits:** filled in the next commit
- **Looking back:** —

## Anything else

Optional: known limitations, shortcuts you took because of the five-day window, or what you'd build next.
