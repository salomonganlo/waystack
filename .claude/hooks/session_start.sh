#!/usr/bin/env bash
# SessionStart: start every session from the real state of the submission.
# Stdout is added to Claude's context.
set -uo pipefail
cd "${CLAUDE_PROJECT_DIR:-$(dirname "$0")/../..}" || exit 0
input=$(cat)

# Export (redacted) any earlier session logs not yet exported: covers crashes.
python3 .claude/hooks/export_session_log.py --catch-up --quiet <<<"$input" >/dev/null 2>&1 || true

echo "== Waystack hackathon session =="
python3 scripts/check_submission.py --brief 2>&1 || true
echo "Reminders: Python-only stack · no secrets · no history rewrites · log decisions with /decision, commit with /commit."
exit 0
