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
