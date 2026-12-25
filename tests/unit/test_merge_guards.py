"""Guards against the leftovers of parallel feature branches: two Alembic heads,
committed conflict markers, and a Stop hook that fails on someone else's merge."""

import json
import os
import shutil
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


def test_a_migration_with_a_computed_down_revision_is_named_not_a_traceback(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    versions = tmp_path / "migrations" / "versions"
    versions.mkdir(parents=True)
    (versions / "a.py").write_text(migration("a", None))
    (versions / "b.py").write_text('revision = "b"\ndown_revision = parent()\n')

    assert heads_script.main([], root=tmp_path) == 1
    assert "b.py: cannot read down_revision" in capsys.readouterr().err


def test_a_migration_with_a_syntax_error_is_named_not_a_traceback(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    versions = tmp_path / "migrations" / "versions"
    versions.mkdir(parents=True)
    (versions / "a.py").write_text(migration("a", None))
    (versions / "b.py").write_text('revision = "b"\ndown_revision = ("a"\n')

    assert heads_script.main([], root=tmp_path) == 1
    assert "b.py: cannot parse" in capsys.readouterr().err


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


def test_a_staged_submodule_is_skipped(tmp_path: Path) -> None:
    repo = init_repo(tmp_path / "repo")
    commit = "1" * 40  # a gitlink names a commit of another repo, absent from this one
    git(repo, "update-index", "--add", "--cacheinfo", f"160000,{commit},vendor/lib")

    assert markers_script.main(root=repo) == 0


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


# --- Merges through the git hooks ----------------------------------------------------------

WORKLOG = """# Worklog

### D1. Choose the stack
- **Commits:** filled in the next commit
"""


GIT_AS_TEST_USER = ["git", "-c", "user.name=Test", "-c", "user.email=test@example.com"]


@pytest.fixture
def hooked_repo(tmp_path: Path) -> Path:
    """A repo running this project's git hooks, with a decision commit on a side branch."""
    repo = init_repo(tmp_path / "repo")
    shutil.copytree(PROJECT_ROOT / ".githooks", repo / ".githooks")
    shutil.copytree(
        PROJECT_ROOT / "scripts", repo / "scripts", ignore=shutil.ignore_patterns("__pycache__")
    )
    (repo / ".worklog").mkdir()
    (repo / ".worklog" / "README.md").write_text(WORKLOG)
    git(repo, "config", "core.hooksPath", ".githooks")
    git(repo, "add", ".")
    git(repo, "commit", "--no-verify", "-q", "-m", "Start")
    git(repo, "switch", "-q", "-c", "side")
    git(repo, "commit", "--allow-empty", "--no-verify", "-q", "-m", "Pick it\n\nDecision: D1")
    git(repo, "switch", "-q", "main")
    return repo


def sync_check(repo: Path) -> int:
    script = repo / "scripts" / "sync_decision_commits.py"
    return subprocess.run(["python3", script, "--check"], cwd=repo, check=False).returncode


def merge(repo: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [*GIT_AS_TEST_USER, "merge", *args],
        cwd=repo,
        capture_output=True,
        text=True,
        check=False,
    )


def merge_in_progress(repo: Path) -> bool:
    return (repo / git(repo, "rev-parse", "--git-path", "MERGE_HEAD")).is_file()


def test_an_automatic_merge_stops_before_its_commit_so_pre_commit_runs(
    hooked_repo: Path,
) -> None:
    result = merge(hooked_repo, "--no-ff", "--no-edit", "side")

    assert result.returncode != 0
    assert "git commit" in result.stderr
    assert merge_in_progress(hooked_repo)
    git(hooked_repo, "commit", "-q", "--no-edit")
    assert sync_check(hooked_repo) == 0


def test_a_merge_that_skips_the_hooks_warns_that_a_follow_up_commit_is_needed(
    hooked_repo: Path,
) -> None:
    result = merge(hooked_repo, "--no-ff", "--no-edit", "--no-verify", "side")

    assert result.returncode == 0
    assert "follow-up commit" in result.stderr
    assert "sync_decision_commits.py" in result.stderr


def test_a_fast_forward_gives_no_warning(hooked_repo: Path) -> None:
    result = merge(hooked_repo, "--ff-only", "side")

    assert result.returncode == 0
    assert "post-merge" not in result.stderr


def test_a_merge_finished_by_a_commit_leaves_the_worklog_in_sync(hooked_repo: Path) -> None:
    git(hooked_repo, "merge", "--no-commit", "--no-ff", "side")
    git(hooked_repo, "commit", "-q", "-m", "Merge side")

    assert sync_check(hooked_repo) == 0


# --- The hooks' scripts on an older system Python ----------------------------------------

SYSTEM_PYTHON = Path("/usr/bin/python3")


def system_python_is_before_3_10() -> bool:
    if not SYSTEM_PYTHON.exists():
        return False
    result = subprocess.run(
        [SYSTEM_PYTHON, "-c", "import sys; sys.exit(sys.version_info < (3, 10))"], check=False
    )
    return result.returncode == 1


@pytest.mark.skipif(
    not system_python_is_before_3_10(),
    reason="needs a system python3 older than 3.10 (a GUI git client may pick it)",
)
@pytest.mark.parametrize(
    "args",
    [
        ["sync_decision_commits.py", "--check"],
        ["scan_staged.py"],
        ["check_leaks.py"],
        ["check_conflict_markers.py"],
        ["check_alembic_heads.py", "--staged"],
        ["check_submission.py", "--brief"],
        ["validate_decision_trailer.py", "MSG"],
        # The hook runs it with the project's Python (the app has 3.12 syntax), but the
        # script itself stays 3.9-safe: here on a route file 3.9 can parse.
        ["check_async_db.py", "app/api/evidence.py"],
    ],
    ids=lambda args: args[0],
)
def test_the_hooks_scripts_run_on_python_3_9(tmp_path: Path, args: list[str]) -> None:
    message = tmp_path / "msg"
    message.write_text("Tidy the hooks\n")
    script, *rest = args
    rest = [str(message) if arg == "MSG" else arg for arg in rest]

    result = subprocess.run(
        [SYSTEM_PYTHON, PROJECT_ROOT / "scripts" / script, *rest],
        cwd=PROJECT_ROOT,
        capture_output=True,
        text=True,
        check=False,
    )

    assert "Traceback" not in result.stderr, result.stderr
    assert "SyntaxError" not in result.stderr, result.stderr
