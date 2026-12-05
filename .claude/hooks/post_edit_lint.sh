#!/usr/bin/env bash
# PostToolUse on Write|Edit|MultiEdit: keep Python idiomatic and type-clean.
# Judges score "how idiomatic your code is in the stack you built in".
# Exit 2 sends remaining problems back to Claude so it fixes them right away.
set -uo pipefail
input=$(cat)
file=$(jq -r '.tool_input.file_path // empty' <<<"$input")
[[ "$file" == *.py && -f "$file" ]] || exit 0
cd "${CLAUDE_PROJECT_DIR:-$(dirname "$0")/../..}" || exit 0

if [[ -x .venv/bin/ruff ]]; then ruff=(.venv/bin/ruff); else ruff=(uvx --quiet ruff); fi
"${ruff[@]}" format --quiet --force-exclude "$file" >/dev/null 2>&1
lint=$("${ruff[@]}" check --fix --quiet --force-exclude "$file" 2>&1)
status=$?

types=""
if [[ -x .venv/bin/pyright ]]; then
  types=$(.venv/bin/pyright "$file" 2>&1 | grep -E "error|warning" | grep -v "0 errors")
fi

if [[ $status -ne 0 || -n "$types" ]]; then
  {
    echo "Lint/type issues in $file (fix before moving on):"
    [[ $status -ne 0 ]] && echo "$lint"
    [[ -n "$types" ]] && echo "$types"
  } >&2
  exit 2
fi
exit 0
