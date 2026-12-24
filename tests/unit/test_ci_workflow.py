"""The CI workflow's own security rules (#249)."""

import re

from app.config import PROJECT_ROOT

WORKFLOW = PROJECT_ROOT / ".github" / "workflows" / "ci.yml"
USES = re.compile(r"^\s*-?\s*uses:\s*(\S+)(.*)$", re.MULTILINE)


def test_every_action_is_pinned_to_a_full_commit_sha_with_its_tag_in_a_comment() -> None:
    steps = USES.findall(WORKFLOW.read_text(encoding="utf-8"))

    assert steps
    for action, rest in steps:
        assert re.fullmatch(r"[\w.-]+/[\w.-]+@[0-9a-f]{40}", action), action
        assert re.fullmatch(r"\s*# v\d+(\.\d+)*\b.*", rest), action


def test_ci_runs_the_strict_worklog_check() -> None:
    """A pull request whose tip is a Decision commit would leave the base branch's Commits
    fields stale after its merge, so CI fails it: no pending head is allowed (#249)."""
    text = WORKFLOW.read_text(encoding="utf-8")

    assert re.search(r"python3 scripts/sync_decision_commits\.py --check\s*$", text, re.M)
    assert "--allow-pending-head" not in text


def test_ci_runs_the_self_test_of_the_guard_hooks() -> None:
    text = WORKFLOW.read_text(encoding="utf-8")

    assert re.search(r"^\s*run: uv run python scripts/selftest_hooks\.py\s*$", text, re.M)
