"""The submission check traces decisions through the checked-out branch's history only."""

from pathlib import Path

import pytest

from tests.scratch_repo import commit, git, init_repo, load_script


def test_a_decision_traced_only_on_an_unmerged_branch_counts_as_untraced(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = init_repo(tmp_path / "repo")
    commit(repo, "Choose the stack\n\nDecision: D1")
    git(repo, "switch", "-q", "-c", "feature")
    commit(repo, "Unmerged work\n\nDecision: D2")
    git(repo, "switch", "-q", "main")
    check = load_script("check_submission")
    monkeypatch.setattr(check, "ROOT", repo)

    assert check.untraced_decisions([1, 2]) == ["D2"]


def worklog_room(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, lines: int) -> list[str]:
    """The worklog checks' names and verdicts for a worklog of `lines` lines (as `wc -l` counts)."""
    worklog = tmp_path / "README.md"
    worklog.write_text("".join(f"line {n}\n" for n in range(lines)), encoding="utf-8")
    check = load_script("check_submission")
    monkeypatch.setattr(check, "ROOT", tmp_path)
    monkeypatch.setattr(check, "WORKLOG", worklog)
    return [f"{'ok' if r.ok else 'warn'}: {r.name}" for r in check.check_worklog(final=False)]


def test_the_worklog_check_reports_the_line_count_and_the_room_left(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    results = worklog_room(tmp_path, monkeypatch, 185)

    assert "ok: Worklog has room for new decisions (185 lines, 15 left before 200)" in results


def test_the_worklog_check_warns_when_fewer_than_15_lines_are_left(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    results = worklog_room(tmp_path, monkeypatch, 186)

    assert "warn: Worklog has room for new decisions (186 lines, 14 left before 200)" in results


def test_a_nearly_full_worklog_is_a_warning_even_in_the_final_check(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    worklog_room(tmp_path, monkeypatch, 190)
    check = load_script("check_submission")
    monkeypatch.setattr(check, "ROOT", tmp_path)
    monkeypatch.setattr(check, "WORKLOG", tmp_path / "README.md")

    check.run("final", leaks=False)

    assert "⚠️  Worklog has room for new decisions (190 lines, 10 left before 200)" in (
        capsys.readouterr().out
    )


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
