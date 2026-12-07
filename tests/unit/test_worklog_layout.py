"""Decisions are written in the compact layout (#130, #133), and the worklog scripts read it."""

import re
from pathlib import Path

import pytest

from app.config import PROJECT_ROOT
from tests.scratch_repo import commit, init_repo, load_script

COMPACT = (
    "## Decisions\n"
    "### D1. Pick the stack\n"
    "- **When:** day 1 · **Area:** architecture · **Looking back:** — · **Context:** a choice. "
    "**Options considered:** Python only; a TypeScript frontend.\n"
    "- **Choice:** Python only. · **Why:** one stack.\n"
    "- **Agent's role:** proposed both.\n"
    "- **Commits:** filled in the next commit\n"
)

ONE_BULLET_PER_FIELD = (
    "## Decisions\n"
    "### D1. Pick the stack\n\n"
    "- **When:** day 1\n"
    "- **Area:** architecture\n"
    "- **Context:** a choice\n"
    "- **Options considered:** Python only; a TypeScript frontend\n"
    "- **Choice:** Python only\n"
    "- **Why:** one stack\n"
    "- **Agent's role:** proposed both\n"
    "- **Commits:** filled in the next commit\n"
    "- **Looking back:** —\n"
)


def worklog_verdicts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, text: str
) -> dict[str, tuple[bool, str]]:
    worklog = tmp_path / "README.md"
    worklog.write_text(text, encoding="utf-8")
    check = load_script("check_submission")
    monkeypatch.setattr(check, "ROOT", tmp_path)
    monkeypatch.setattr(check, "WORKLOG", worklog)
    return {r.name: (r.ok, r.detail) for r in check.check_worklog(final=False)}


def test_the_submission_check_finds_every_template_field_in_a_compact_entry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    verdicts = worklog_verdicts(tmp_path, monkeypatch, COMPACT)

    assert verdicts["Every decision has all template fields"] == (True, "")


def test_the_submission_check_names_a_field_missing_from_a_compact_entry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    text = COMPACT.replace(" · **Why:** one stack.", "")

    verdicts = worklog_verdicts(tmp_path, monkeypatch, text)

    assert verdicts["Every decision has all template fields"] == (False, "D1: Why")


def test_the_sync_fills_and_checks_the_commits_line_of_a_compact_entry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = init_repo(tmp_path / "repo")
    first = commit(repo, "Pick the stack\n\nDecision: D1")
    (repo / ".worklog").mkdir()
    worklog = repo / ".worklog" / "README.md"
    worklog.write_text(COMPACT, encoding="utf-8")
    sync = load_script("sync_decision_commits")
    monkeypatch.setattr(sync, "ROOT", repo)
    monkeypatch.setattr(sync, "WORKLOG", worklog)

    assert sync.main(["--check"]) == 1
    assert sync.main([]) == 0
    assert sync.main(["--check"]) == 0
    assert worklog.read_text(encoding="utf-8") == COMPACT.replace(
        "filled in the next commit", f"`{first}`"
    )


@pytest.mark.parametrize(
    ("text", "verdict"),
    [
        (COMPACT, (True, "")),
        (ONE_BULLET_PER_FIELD, (False, "D1")),
        (COMPACT.replace(" · **Why:**", "\n- **Why:**"), (False, "D1")),
        (COMPACT.replace("**Looking back:** — · ", ""), (False, "D1")),
    ],
    ids=["compact", "one-bullet-per-field", "why-on-its-own-line", "field-missing"],
)
def test_the_submission_check_names_the_entries_not_in_the_compact_layout(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, text: str, verdict: tuple[bool, str]
) -> None:
    verdicts = worklog_verdicts(tmp_path, monkeypatch, text)

    assert verdicts["Every decision uses the compact layout"] == verdict


def test_every_logged_decision_uses_the_compact_layout(monkeypatch: pytest.MonkeyPatch) -> None:
    check = load_script("check_submission")
    monkeypatch.setattr(check, "git", lambda *args: "")  # no history checks: the text only

    verdicts = {r.name: (r.ok, r.detail) for r in check.check_worklog(final=False)}

    assert verdicts["Every decision uses the compact layout"] == (True, "")


def test_the_decision_skill_writes_a_compact_entry() -> None:
    skill = (PROJECT_ROOT / ".claude" / "skills" / "decision" / "SKILL.md").read_text("utf-8")
    template = re.search(r"(?ms)^\s*```\w*\n(\s*### Dn\. .*?)^\s*```", skill)
    assert template, "no fenced ### Dn. template in the skill"
    heading, body = template.group(1).strip().split("\n", 1)
    worklog = load_script("_worklog")

    assert heading.startswith("### Dn. ")
    assert worklog.is_compact("\n".join(line.strip() for line in body.splitlines()))


def test_the_worklog_rule_lists_the_fields_in_layout_order() -> None:
    rule = (PROJECT_ROOT / ".claude" / "rules" / "worklog.md").read_text("utf-8")
    listed = re.search(r"(?m)^- Compact layout.*?: (When, .*?)\.?$", rule)
    assert listed, "no compact-layout line in the worklog rule"
    worklog = load_script("_worklog")

    assert [re.sub(r" \(.*\)", "", f) for f in listed.group(1).split(", ")] == list(
        worklog.FIELDS
    )
