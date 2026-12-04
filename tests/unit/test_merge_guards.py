"""Guards against the leftovers of parallel feature branches: two Alembic heads,
committed conflict markers, and a Stop hook that fails on someone else's merge."""

import json
import os
import subprocess
from pathlib import Path

import pytest

from app.config import PROJECT_ROOT
from tests.scratch_repo import git, init_repo, load_script

heads_script = load_script("check_alembic_heads")
markers_script = load_script("check_conflict_markers")

# Built at runtime so this file holds no conflict marker of its own.
START, MIDDLE, END = "<" * 7, "=" * 7, ">" * 7


def migration(revision: str, down: str | tuple[str, ...] | None) -> str:
    return (
        '"""A migration."""\n\n'
        "from collections.abc import Sequence\n\n"
        f"revision: str = {revision!r}\n"
        f"down_revision: str | Sequence[str] | None = {down!r}\n"
    )


# --- Alembic heads --------------------------------------------------------------------------


def test_a_linear_history_has_one_head() -> None:
    sources = {"a.py": migration("a", None), "b.py": migration("b", "a")}

    assert heads_script.heads(sources) == ["b"]


def test_two_branches_on_the_same_parent_have_two_heads() -> None:
    sources = {
        "a.py": migration("a", None),
        "b.py": migration("b", "a"),
        "c.py": migration("c", "a"),
    }

    assert heads_script.heads(sources) == ["b", "c"]


def test_a_merge_revision_joins_two_heads_into_one() -> None:
    sources = {
        "a.py": migration("a", None),
        "b.py": migration("b", "a"),
        "c.py": migration("c", "a"),
        "m.py": migration("m", ("b", "c")),
    }

    assert heads_script.heads(sources) == ["m"]


def test_the_projects_migrations_have_one_head() -> None:
    assert heads_script.main([]) == 0


def test_the_staged_check_rejects_a_second_head(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    repo = init_repo(tmp_path / "repo")
    versions = repo / "migrations" / "versions"
    versions.mkdir(parents=True)
    (versions / "a.py").write_text(migration("a", None))
    (versions / "b.py").write_text(migration("b", "a"))
    git(repo, "add", ".")
    assert heads_script.main(["--staged"], root=repo) == 0

    (versions / "c.py").write_text(migration("c", "a"))
    git(repo, "add", ".")

    assert heads_script.main(["--staged"], root=repo) == 1
    assert "b, c" in capsys.readouterr().err


def test_the_commit_check_reads_the_pushed_commit_not_the_working_tree(tmp_path: Path) -> None:
    repo = init_repo(tmp_path / "repo")
    versions = repo / "migrations" / "versions"
    versions.mkdir(parents=True)
    (versions / "a.py").write_text(migration("a", None))
    (versions / "b.py").write_text(migration("b", "a"))
    (versions / "c.py").write_text(migration("c", "a"))
    git(repo, "add", ".")
    git(repo, "commit", "-q", "--no-verify", "-m", "two heads")
    (versions / "c.py").unlink()

    assert heads_script.main(["--rev", "HEAD"], root=repo) == 1


# --- Conflict markers -----------------------------------------------------------------------


def test_a_conflicted_hunk_is_found() -> None:
    text = f"x = 1\n{START} HEAD\ny = 2\n{MIDDLE}\ny = 3\n{END} develop\n"

    assert markers_script.marker_lines(text) == [2, 4, 6]


def test_a_markdown_setext_underline_is_not_a_marker() -> None:
    text = f"Title\n{MIDDLE}\n\nBody\n"

    assert markers_script.marker_lines(text) == []


def test_a_left_over_end_marker_alone_is_found() -> None:
    assert markers_script.marker_lines(f"ok\n{END} feature/1-x\n") == [2]


def test_staged_files_with_markers_are_rejected(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    repo = init_repo(tmp_path / "repo")
    (repo / "README.md").write_text(f"Title\n{MIDDLE}\n")
    (repo / "models.py").write_text(f"{START} HEAD\na = 1\n{MIDDLE}\na = 2\n{END} develop\n")
    git(repo, "add", "README.md")
    assert markers_script.main(root=repo) == 0

    git(repo, "add", "models.py")

    assert markers_script.main(root=repo) == 1
    assert "models.py:1" in capsys.readouterr().err


# --- Stop hook ------------------------------------------------------------------------------


def run_stop_hook(project: Path, stub_bin: Path) -> subprocess.CompletedProcess[str]:
    env = {
        **os.environ,
        "CLAUDE_PROJECT_DIR": str(project),
        "PATH": f"{stub_bin}{os.pathsep}{os.environ['PATH']}",
    }
    return subprocess.run(
        [PROJECT_ROOT / ".claude" / "hooks" / "stop_checks.sh"],
        input=json.dumps({"session_id": "test", "stop_hook_active": False}),
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )


@pytest.fixture
def failing_project(tmp_path: Path) -> tuple[Path, Path, Path]:
    """A project whose tests fail, with `uv` stubbed to record that it ran."""
    project = init_repo(tmp_path / "project")
    (project / "pyproject.toml").write_text("")
    (project / "tests").mkdir()
    calls = tmp_path / "uv-calls"
    stub_bin = tmp_path / "bin"
    stub_bin.mkdir()
    uv = stub_bin / "uv"
    uv.write_text(f'#!/usr/bin/env bash\necho "$*" >> {calls}\necho "1 failed"\nexit 1\n')
    uv.chmod(0o755)
    return project, stub_bin, calls


def test_the_stop_hook_runs_the_fast_suite_on_a_clean_tree(
    failing_project: tuple[Path, Path, Path],
) -> None:
    project, stub_bin, calls = failing_project

    result = run_stop_hook(project, stub_bin)

    assert result.returncode == 2
    assert "pytest" in calls.read_text()


@pytest.mark.parametrize("marker", ["MERGE_HEAD", "CHERRY_PICK_HEAD", "REVERT_HEAD"])
def test_the_stop_hook_skips_tests_while_a_merge_is_in_progress(
    failing_project: tuple[Path, Path, Path], marker: str
) -> None:
    project, stub_bin, calls = failing_project
    head = git(project, "rev-parse", "--git-path", marker)
    git(project, "commit", "--allow-empty", "--no-verify", "-q", "-m", "base")
    (project / head).write_text(git(project, "rev-parse", "HEAD") + "\n")

    result = run_stop_hook(project, stub_bin)

    assert result.returncode == 0
    assert not calls.exists()
    assert "in progress" in result.stdout
