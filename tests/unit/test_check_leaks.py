"""The leak check stops a bad file at commit and at push, whatever its size (#255).

Everything runs in scratch repos with an invented identity. The leak-shaped values are fake and
built at runtime.
"""

import re
import shutil
import subprocess
import sys
from pathlib import Path
from types import ModuleType

import pytest

from app.config import PROJECT_ROOT
from tests.scratch_repo import git, init_repo, load_script

SECRET = "sk-" + "fake" * 8
HOST = "Demo-MacBook-Pro" + ".local"
LOG = "agent-logs/2026-01-01-1.jsonl"


@pytest.fixture
def repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A repo with this project's hooks and scripts, pushed once to a local remote."""
    home = tmp_path / "home" / "fakeuser"
    home.mkdir(parents=True)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USER", "fakeuser")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(tmp_path / "no-global-gitconfig"))
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    monkeypatch.delenv("GITHUB_ACTIONS", raising=False)
    monkeypatch.delenv("WAYSTACK_REDACT_EXTRA", raising=False)
    remote = init_repo(tmp_path / "remote.git")
    git(remote, "config", "receive.denyCurrentBranch", "ignore")
    repo = init_repo(tmp_path / "repo")
    shutil.copytree(PROJECT_ROOT / ".githooks", repo / ".githooks")
    shutil.copytree(
        PROJECT_ROOT / "scripts", repo / "scripts", ignore=shutil.ignore_patterns("__pycache__")
    )
    (repo / ".gitignore").write_text("__pycache__/\n")
    (repo / ".worklog").mkdir()
    (repo / ".worklog" / "README.md").write_text("# Worklog\n")
    git(repo, "remote", "add", "origin", str(remote))
    git(repo, "config", "core.hooksPath", ".githooks")
    git(repo, "add", ".")
    git(repo, "commit", "--no-verify", "-q", "-m", "Start")
    git(repo, "push", "-q", "--no-verify", "origin", "main")
    monkeypatch.chdir(repo)
    return repo


@pytest.fixture
def check_leaks(repo: Path) -> ModuleType:
    """The script, loaded once the scratch identity is set, so that it looks for that one."""
    load_script("_leaks")
    return load_script("check_leaks")


def write(repo: Path, rel: str, text: str) -> None:
    (repo / rel).parent.mkdir(parents=True, exist_ok=True)
    (repo / rel).write_text(text, encoding="utf-8")


def run(repo: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", "-c", "user.name=Test", "-c", "user.email=test@example.com", *args],
        cwd=repo,
        capture_output=True,
        text=True,
        check=False,
    )


def commit_unchecked(repo: Path, message: str) -> None:
    git(repo, "add", "-A")
    git(repo, "commit", "--no-verify", "-q", "-m", message)


def test_a_log_over_5_mb_that_leaks_cannot_be_committed(repo: Path) -> None:
    write(repo, LOG, '{"text": "fine"}\n' * 400_000 + f'{{"text": "on {HOST}"}}\n')
    assert (repo / LOG).stat().st_size > 5_000_000
    git(repo, "add", LOG)

    result = run(repo, "commit", "-m", "Update session logs")

    assert result.returncode != 0
    assert f"{LOG}: machine hostname (line 400001)" in result.stderr
    assert HOST not in result.stderr + result.stdout


def test_the_commit_check_reads_the_staged_content_not_the_file_on_disk(
    repo: Path, check_leaks: ModuleType
) -> None:
    write(repo, LOG, f"{SECRET}\n")
    git(repo, "add", LOG)
    write(repo, LOG, "clean\n")

    assert check_leaks.main(["--staged"], root=repo) == 1

    git(repo, "add", LOG)
    assert check_leaks.main(["--staged"], root=repo) == 0


def test_a_clean_commit_and_push_pass(repo: Path) -> None:
    write(repo, LOG, '{"text": "fine"}\n')
    git(repo, "add", LOG)

    committed = run(repo, "commit", "-m", "Update session logs")
    pushed = run(repo, "push", "origin", "main")

    assert committed.returncode == 0, committed.stderr
    assert pushed.returncode == 0, pushed.stderr


def test_a_leak_removed_by_a_later_commit_cannot_be_pushed(
    repo: Path, check_leaks: ModuleType
) -> None:
    write(repo, LOG, f"{SECRET}\n")
    commit_unchecked(repo, "Leak")
    write(repo, LOG, "clean\n")
    commit_unchecked(repo, "Clean up")
    assert check_leaks.main([], root=repo) == 0  # the final tree is clean

    result = run(repo, "push", "origin", "main")

    assert result.returncode != 0
    assert f"{LOG}: secret (openai-key) (line 1)" in result.stderr
    assert SECRET not in result.stderr + result.stdout


def test_a_leak_made_in_a_merge_commit_cannot_be_pushed(repo: Path) -> None:
    git(repo, "switch", "-q", "-c", "side")
    write(repo, "side.txt", "side\n")
    commit_unchecked(repo, "Side")
    git(repo, "switch", "-q", "main")
    write(repo, "main.txt", "main\n")
    commit_unchecked(repo, "Main")
    git(repo, "merge", "-q", "--no-commit", "--no-ff", "side")
    write(repo, "side.txt", f"{SECRET}\n")
    commit_unchecked(repo, "Merge side")

    result = run(repo, "push", "origin", "main")

    assert result.returncode != 0
    assert "side.txt: secret (openai-key) (line 1)" in result.stderr


def test_a_new_branch_is_checked_against_what_the_remote_holds(
    repo: Path, check_leaks: ModuleType
) -> None:
    write(repo, "old.md", f"{HOST}\n")
    commit_unchecked(repo, "Already published")
    git(repo, "push", "-q", "--no-verify", "origin", "main")
    git(repo, "switch", "-q", "-c", "feature")
    write(repo, "new.txt", "clean\n")
    commit_unchecked(repo, "Clean work")

    line = f"refs/heads/feature {git(repo, 'rev-parse', 'HEAD')} refs/heads/feature {'0' * 40}"

    assert [b.path for b in check_leaks.pushed_blobs(repo, "origin", [line])] == ["new.txt"]


def test_known_content_moved_into_the_logs_is_checked_as_a_log(repo: Path) -> None:
    write(repo, "app/notes.py", f"# {HOST}\n")  # hostnames count only in logs and Markdown
    commit_unchecked(repo, "Source")
    git(repo, "push", "-q", "origin", "main")
    git(repo, "mv", "app/notes.py", "agent-logs-moved.py")
    (repo / "agent-logs").mkdir()
    git(repo, "mv", "agent-logs-moved.py", LOG)
    commit_unchecked(repo, "Move")

    result = run(repo, "push", "origin", "main")

    assert result.returncode != 0
    assert f"{LOG}: machine hostname (line 1)" in result.stderr


def test_a_push_that_cannot_be_read_fails(repo: Path, check_leaks: ModuleType) -> None:
    line = f"refs/heads/x {'1' * 40} refs/heads/x {'0' * 40}"

    with pytest.raises(subprocess.CalledProcessError):
        check_leaks.pushed_blobs(repo, "origin", [line])


def test_the_full_check_covers_modified_and_new_files_and_env_files(
    repo: Path, check_leaks: ModuleType, capsys: pytest.CaptureFixture[str]
) -> None:
    write(repo, ".gitignore", f"__pycache__/\n{SECRET}\n")
    write(repo, LOG, '{"sessionId": "1"}\n')
    write(repo, "sub/.env", "NAME=value\n")

    assert check_leaks.main([], root=repo) == 1

    err = capsys.readouterr().err
    assert ".gitignore: secret (openai-key) (line 2)" in err
    assert f"{LOG}: account/session id field (line 1)" in err
    assert "sub/.env: env files are never committed" in err


def test_many_large_files_are_checked_in_parallel(
    repo: Path,
    check_leaks: ModuleType,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(check_leaks, "PARALLEL_FROM", 1)
    monkeypatch.setattr(check_leaks, "BATCH_BYTES", 1)
    for n in range(4):
        write(repo, f"agent-logs/{n}.jsonl", f"{n}\nfakeuser {SECRET}\n")
    git(repo, "add", ".")

    assert check_leaks.main([], root=repo) == 1

    err = capsys.readouterr().err
    for n in range(4):
        assert f"agent-logs/{n}.jsonl: secret (openai-key) (line 2)" in err
        assert f"agent-logs/{n}.jsonl: {check_leaks._leaks.PERSONAL} (line 2)" in err


def test_the_hooks_and_ci_run_the_check() -> None:
    def text(rel: str) -> str:
        return (PROJECT_ROOT / rel).read_text(encoding="utf-8")

    assert "scripts/scan_staged.py" in text(".githooks/pre-commit")
    assert 'scripts/check_leaks.py" --push "$1"' in text(".githooks/pre-push")
    assert re.search(
        r"^\s*run: python3 scripts/check_leaks\.py$", text(".github/workflows/ci.yml"), re.M
    )


def test_the_projects_files_and_session_logs_hold_no_leak() -> None:
    result = subprocess.run(
        [sys.executable, PROJECT_ROOT / "scripts" / "check_leaks.py"],
        cwd=PROJECT_ROOT,
        capture_output=True,
        text=True,
        check=False,
    )

    assert (result.returncode, result.stderr) == (0, "")
