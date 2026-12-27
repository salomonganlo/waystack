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


def test_ci_checks_where_node_files_live() -> None:
    text = WORKFLOW.read_text(encoding="utf-8")

    assert re.search(r"^\s*run: python3 scripts/check_node_files\.py\s*$", text, re.M)


def test_ci_checks_that_the_websites_api_description_is_up_to_date() -> None:
    text = WORKFLOW.read_text(encoding="utf-8")

    command = r"uv run python \.\./scripts/export_openapi\.py --check"
    assert re.search(rf"^\s*run: {command}\s*$", text, re.M)


def test_ci_runs_the_self_test_of_the_guard_hooks() -> None:
    text = WORKFLOW.read_text(encoding="utf-8")

    assert re.search(r"^\s*run: uv run python scripts/selftest_hooks\.py\s*$", text, re.M)


def test_ci_runs_the_suite_in_parallel() -> None:
    """In one process it reached the job's time limit (#255)."""
    text = WORKFLOW.read_text(encoding="utf-8")

    assert re.search(r"^\s*run: uv run pytest -n 4\s*$", text, re.M)
