---
name: export-logs
description: Export and redact all Claude Code session logs of this project into agent-logs/ and verify they are clean. Use before the final commit, before submitting, or when the user asks to update the session logs.
---

# Export session logs

1. `python3 .claude/hooks/export_session_log.py --all --force` — re-exports every session of this project, redacted (paths, emails, account and session IDs, secrets, username and name).
2. `python3 scripts/redact_logs.py --check agent-logs/` — must print nothing and exit 0. If it reports a leak, extend `scripts/_leaks.py` or `scripts/redact_logs.py` (never hand-edit logs), then repeat step 1.
3. If the user has other identifiers to hide (company, handle), they can pass them for this run only: `WAYSTACK_REDACT_EXTRA="a,b" python3 …` — never write them into the repo.
4. Stage `agent-logs/` and commit with `/commit` (subject like "Update session logs").
