#!/usr/bin/env bash
# Stop hook: don't end a turn with a broken fast test suite.
# Safeguards (no infinite loop, TDD-friendly):
#   - exits 0 when stop_hook_active is true (already continuing from this hook)
#   - pytest exit 5 (no tests collected) counts as a pass
#   - tests marked `wip` or `slow` are skipped, so red TDD steps can be marked wip
#   - blocks at most 2 times per session, counted in .claude/tmp/ (gitignored)
#   - skips the tests while a merge, rebase, cherry-pick or revert is in progress:
#     the tree is half-merged on purpose (git-path, so it works in worktrees too)
set -uo pipefail
input=$(cat)
[[ "$(jq -r '.stop_hook_active // false' <<<"$input")" == "true" ]] && exit 0
cd "${CLAUDE_PROJECT_DIR:-$(dirname "$0")/../..}" || exit 0
[[ -f pyproject.toml && -d tests ]] || exit 0

for op in MERGE_HEAD REBASE_HEAD CHERRY_PICK_HEAD REVERT_HEAD rebase-merge rebase-apply; do
  path=$(git rev-parse --git-path "$op" 2>/dev/null) || break
  if [[ -e "$path" ]]; then
    msg="Stop hook: a git ${op%_HEAD} is in progress ($op), so the fast tests were skipped. Finish it and resolve every conflict marker before relying on the suite."
    jq -cn --arg m "$msg" '{systemMessage: $m}'
    exit 0
  fi
done

session=$(jq -r '.session_id // "default"' <<<"$input" | tr -cd 'A-Za-z0-9-')
counter=".claude/tmp/stop-${session}.count"
mkdir -p .claude/tmp

out=$(uv run --quiet pytest -q -x --no-header -m "not wip and not slow" 2>&1)
code=$?
if [[ $code -eq 0 || $code -eq 5 ]]; then
  rm -f "$counter"
  exit 0
fi

count=$(cat "$counter" 2>/dev/null || echo 0)
if (( count >= 2 )); then
  echo "Fast tests still failing after 2 attempts; letting you stop. Tell the user which tests fail." >&2
  exit 0
fi
echo $((count + 1)) > "$counter"
{
  echo "Fast tests fail (pytest exit $code). Fix them, or mark an intentional red TDD test with @pytest.mark.wip:"
  tail -n 30 <<<"$out"
} >&2
exit 2
