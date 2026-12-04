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
