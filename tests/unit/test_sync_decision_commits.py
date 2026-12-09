"""The worklog's Commits fields list only commits of the checked-out branch."""

import importlib.util
import subprocess
from pathlib import Path
from types import ModuleType

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "sync_decision_commits.py"


def load_sync_script() -> ModuleType:
    spec = importlib.util.spec_from_file_location("sync_decision_commits", SCRIPT)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def git(repo: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-c", "user.name=Test", "-c", "user.email=test@example.com", *args],
        cwd=repo,
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()


def commit(repo: Path, message: str) -> str:
    git(repo, "commit", "--allow-empty", "--no-verify", "-m", message)
    return git(repo, "rev-parse", "--short=7", "HEAD")


def test_commits_on_another_branch_are_left_out(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    git(tmp_path, "init", "-q", "-b", "main")
    on_main = commit(tmp_path, "Choose the stack\n\nDecision: D1")
    git(tmp_path, "switch", "-q", "-c", "feature")
    commit(tmp_path, "Unmerged work\n\nDecision: D1")
    git(tmp_path, "switch", "-q", "main")
    sync = load_sync_script()
    monkeypatch.setattr(sync, "ROOT", tmp_path)

    assert sync.hashes_for(1) == [on_main]


def test_a_merge_in_progress_counts_the_commits_being_merged_in(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    git(tmp_path, "init", "-q", "-b", "main")
    on_main = commit(tmp_path, "Choose the stack\n\nDecision: D1")
    git(tmp_path, "switch", "-q", "-c", "feature")
    on_feature = commit(tmp_path, "Merged-in work\n\nDecision: D1")
    git(tmp_path, "switch", "-q", "main")
    on_main_again = commit(tmp_path, "More main work\n\nDecision: D1")
    git(tmp_path, "merge", "--no-commit", "--no-ff", "-q", "feature")
    sync = load_sync_script()
    monkeypatch.setattr(sync, "ROOT", tmp_path)

    assert sorted(sync.hashes_for(1)) == sorted([on_main, on_feature, on_main_again])


def test_a_merge_in_a_linked_worktree_counts_the_commits_being_merged_in(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    main_repo, linked = tmp_path / "main", tmp_path / "linked"
    main_repo.mkdir()
    git(main_repo, "init", "-q", "-b", "main")
    on_main = commit(main_repo, "Choose the stack\n\nDecision: D1")
    git(main_repo, "branch", "feature")
    git(main_repo, "worktree", "add", "-q", str(linked), "feature")
    on_feature = commit(linked, "Merged-in work\n\nDecision: D1")
    on_main_again = commit(main_repo, "More main work\n\nDecision: D1")
    git(linked, "merge", "--no-commit", "--no-ff", "-q", "main")
    sync = load_sync_script()
    monkeypatch.setattr(sync, "ROOT", linked)

    assert sorted(sync.hashes_for(1)) == sorted([on_main, on_feature, on_main_again])


def test_a_merged_heading_collects_the_commits_of_every_id_it_names(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    git(tmp_path, "init", "-q", "-b", "main")
    first = commit(tmp_path, "Pick Tailwind\n\nDecision: D10")
    second = commit(tmp_path, "Pick the binary source\n\nDecision: D12")
    commit(tmp_path, "Unrelated\n\nDecision: D11")
    sync = load_sync_script()
    monkeypatch.setattr(sync, "ROOT", tmp_path)
    text = (
        "## Decisions\n### D10 + D12. Merged\n- **Commits:** old\n"
        "### D11. Other\n- **Commits:** x\n"
    )

    new = sync.synced(text)

    assert f"- **Commits:** `{first}`, `{second}`\n### D11." in new


# CI runs the strict check (#249): a decision's newest commit missing from its field fails,
# also when it is HEAD or the branch a merge commit brings in (GitHub's pull request merge),
# since that merge would leave the base branch's Commits fields stale.


def write_worklog(repo: Path, commits: str) -> None:
    worklog = repo / ".worklog" / "README.md"
    worklog.parent.mkdir(exist_ok=True)
    worklog.write_text(f"## Decisions\n### D1. Stack\n- **Commits:** {commits}\n")


def check(repo: Path, monkeypatch: pytest.MonkeyPatch) -> int:
    sync = load_sync_script()
    monkeypatch.setattr(sync, "ROOT", repo)
    monkeypatch.setattr(sync, "WORKLOG", repo / ".worklog" / "README.md")
    return sync.main(["--check"])


def test_a_decision_commit_at_head_fails_the_check(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    git(tmp_path, "init", "-q", "-b", "main")
    write_worklog(tmp_path, "filled in the next commit")
    commit(tmp_path, "Choose the stack\n\nDecision: D1")

    assert check(tmp_path, monkeypatch) == 1


def test_a_pull_request_ending_in_a_decision_commit_fails_on_its_merge(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    git(tmp_path, "init", "-q", "-b", "main")
    first = commit(tmp_path, "Choose the stack\n\nDecision: D1")
    git(tmp_path, "switch", "-q", "-c", "feature")
    write_worklog(tmp_path, f"`{first}`")
    commit(tmp_path, "Refine the stack\n\nDecision: D1")
    git(tmp_path, "switch", "-q", "main")
    commit(tmp_path, "Other work")
    git(tmp_path, "merge", "--no-ff", "--no-verify", "-q", "-m", "Merge feature", "feature")

    assert check(tmp_path, monkeypatch) == 1


def test_a_branch_ending_after_its_decision_commit_passes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    git(tmp_path, "init", "-q", "-b", "main")
    write_worklog(tmp_path, "filled in the next commit")
    first = commit(tmp_path, "Choose the stack\n\nDecision: D1")
    write_worklog(tmp_path, f"`{first}`")
    commit(tmp_path, "Record the decision's commit")

    assert check(tmp_path, monkeypatch) == 0


def test_an_older_decision_commit_missing_from_its_field_still_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    git(tmp_path, "init", "-q", "-b", "main")
    write_worklog(tmp_path, "filled in the next commit")
    commit(tmp_path, "Choose the stack\n\nDecision: D1")
    commit(tmp_path, "Later work")

    assert check(tmp_path, monkeypatch) == 1
