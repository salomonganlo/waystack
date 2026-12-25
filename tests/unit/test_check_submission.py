"""The submission check: the stack, the worklog's size and its decision numbers."""

from pathlib import Path

import pytest

from tests.scratch_repo import init_repo, load_script


@pytest.mark.parametrize(("lines", "ok"), [(499, True), (500, False)])
def test_the_worklog_stays_under_500_lines(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, lines: int, ok: bool
) -> None:
    worklog = tmp_path / "README.md"
    worklog.write_text("line\n" * lines, encoding="utf-8")
    check = load_script("check_submission")
    monkeypatch.setattr(check, "WORKLOG", worklog)

    result = check.check_worklog(final=False)[0]

    assert (result.ok, result.hard) == (ok, True)


def test_node_files_are_accepted_in_the_frontend_only(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = init_repo(tmp_path / "repo")
    (repo / "frontend").mkdir()
    (repo / "frontend" / "package.json").write_text("{}")
    check = load_script("check_submission")
    monkeypatch.setattr(check, "ROOT", repo)
    assert check.check_stack().ok

    (repo / "package.json").write_text("{}")

    assert check.check_stack().detail == "package.json"


def test_a_merged_heading_counts_as_each_id_it_names() -> None:
    check = load_script("check_submission")
    text = "### D1. A\n### D2 + D3. B and C\n### D4. D\n"

    assert check.decision_ids(text) == [1, 2, 3, 4]


def test_a_merged_entry_may_sit_before_the_decision_numbered_between_its_ids(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    worklog = tmp_path / "README.md"
    worklog.write_text("### D1 + D3. A\n### D2. B\n", encoding="utf-8")
    check = load_script("check_submission")
    monkeypatch.setattr(check, "WORKLOG", worklog)

    verdicts = {r.name: r.ok for r in check.check_worklog(final=False)}

    assert verdicts["Decision IDs D1..Dn with no gaps or duplicates"]
