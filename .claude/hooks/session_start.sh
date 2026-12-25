#!/usr/bin/env bash
# SessionStart: catch up on session logs and recall the rules the hooks enforce.
# Stdout is added to Claude's context.
set -uo pipefail
cd "${CLAUDE_PROJECT_DIR:-$(dirname "$0")/../..}" || exit 0
input=$(cat)

# Export (redacted) any earlier session logs not yet exported: covers crashes.
python3 .claude/hooks/export_session_log.py --catch-up --quiet <<<"$input" >/dev/null 2>&1 || true

echo "== Waystack session =="
echo "Reminders: no secrets · published history is never rewritten · Node only in frontend/ · decisions go in docs/adr/ · commit with /commit."
exit 0
