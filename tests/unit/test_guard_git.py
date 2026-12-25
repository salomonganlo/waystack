"""The PreToolUse hook that keeps published git history as it is (ADR 0001, #256).

Each test runs the hook on scratch repositories with a local remote."""

import contextlib
import importlib.util
import io
import json
import shutil
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from types import ModuleType

import pytest

from app.config import PROJECT_ROOT
from tests.scratch_repo import commit, git, init_repo

HOOKS = PROJECT_ROOT / ".claude" / "hooks"
BLOCKED, ALLOWED = 2, 0
pytestmark = pytest.mark.slow  # hundreds of git calls; scripts/selftest_hooks.py is quick


def load_guard() -> ModuleType:
    spec = importlib.util.spec_from_file_location("guard_git", HOOKS / "guard_git.py")
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules["guard_git"] = module  # dataclasses look their module up here
    spec.loader.exec_module(module)
    return module


guard = load_guard()


@pytest.fixture(autouse=True)
def no_user_git_config(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(tmp_path / "no-global-gitconfig"))
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")


@pytest.fixture(scope="module")
def template(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """A repo and its remote, made once and copied for each test."""
    root = tmp_path_factory.mktemp("template")
    remote = root / "remote.git"
    remote.mkdir()
    git(remote, "init", "-q", "--bare", "-b", "main")
    repo = init_repo(root / "repo")
    commit(repo, "start")
    git(repo, "remote", "add", "origin", "../remote.git")
    git(repo, "branch", "develop")
    git(repo, "push", "-q", "origin", "main", "develop")
    git(repo, "switch", "-q", "-c", "feature")
    commit(repo, "published")
    git(repo, "push", "-q", "-u", "origin", "feature")
    commit(repo, "local 1")
    commit(repo, "local 2")
    return root


@pytest.fixture
def repo(template: Path, tmp_path: Path) -> Path:
    """On `feature`, with one commit pushed (`published`) and two that are on no remote."""
    shutil.copytree(template, tmp_path / "copy")
    return tmp_path / "copy" / "repo"


@dataclass
class Result:
    returncode: int
    stderr: str


def run_hook(command: str, cwd: Path | None) -> Result:
    """Run the hook in this process: starting Python for each case takes most of the time."""
    payload: dict[str, object] = {"tool_name": "Bash", "tool_input": {"command": command}}
    if cwd is not None:
        payload["cwd"] = str(cwd)
    stderr = io.StringIO()
    with (
        pytest.MonkeyPatch.context() as patch,
        contextlib.redirect_stderr(stderr),
        pytest.raises(SystemExit) as exit_,
    ):
        patch.setattr("sys.stdin", io.StringIO(json.dumps(payload)))
        guard.main()
    assert isinstance(exit_.value.code, int)
    return Result(exit_.value.code, stderr.getvalue())


def verdict(command: str, cwd: Path | None) -> int:
    result = run_hook(command, cwd)
    assert "could not parse" not in result.stderr, result.stderr
    return result.returncode


# --- Rewriting commits that are on no remote -------------------------------------------------


@pytest.mark.parametrize(
    "command",
    [
        "git commit --amend --no-edit",
        "git add . && git commit --amend --no-edit",
        "git commit --fixup HEAD~1",
        "git commit --fixup=HEAD",
        "git commit --fixup=amend:HEAD",
        "git commit --squash=HEAD -m x",
        "git rebase origin/feature",
        "git rebase -i HEAD~2",
        "GIT_SEQUENCE_EDITOR=: git rebase -i --autosquash HEAD~2 2>&1 | tail -5",
        "git rebase",  # onto the upstream, origin/feature
        "git rebase --onto origin/feature HEAD~1",
        "git rebase --onto origin/feature HEAD~1 feature",
        "git rebase --keep-base origin/feature",
        "git rebase -x 'uv run pytest' origin/feature",
        "bash -c 'git rebase origin/feature'",
    ],
)
def test_unpublished_commits_can_be_rewritten(repo: Path, command: str) -> None:
    assert verdict(command, repo) == ALLOWED


@pytest.mark.parametrize(
    "command",
    [
        "git commit --fixup HEAD~2",
        "git commit --squash=origin/feature",
        "git rebase -i HEAD~3",
        "git rebase origin/develop",
        "git rebase --root",
        "git rebase --onto origin/develop HEAD~3",
        "git rebase --onto origin/develop HEAD~3 feature",
        # Only unpublished commits are replayed, but the branch would lose its pushed one.
        "git rebase --onto origin/develop origin/feature",
        "bash -c 'git rebase origin/develop'",
        "eval git rebase origin/develop",
        "sh <<'EOF'\ngit rebase origin/develop\nEOF",
        "echo 'git rebase origin/develop' | bash",
        "echo $(git rebase origin/develop)",
        "cat <<EOF\n$(git rebase origin/develop)\nEOF",
        "git \\\n  rebase origin/develop",
        "timeout 9 git rebase origin/develop",
        "if true; then git rebase origin/develop; fi",
    ],
)
def test_published_commits_cannot_be_rewritten(repo: Path, command: str) -> None:
    result = run_hook(command, repo)

    assert result.returncode == BLOCKED
    assert "on a remote" in result.stderr  # not merely "the hook cannot tell"


def test_a_pushed_commit_cannot_be_amended(repo: Path) -> None:
    git(repo, "push", "-q", "origin", "feature")

    result = run_hook("git commit --amend --no-edit", repo)

    assert result.returncode == BLOCKED
    assert "remote" in result.stderr


def test_a_commit_pushed_to_another_remote_branch_counts_as_published(repo: Path) -> None:
    git(repo, "push", "-q", "origin", "HEAD:refs/heads/backup")

    assert verdict("git commit --amend", repo) == BLOCKED


def test_a_tagged_commit_counts_as_published(repo: Path) -> None:
    git(repo, "tag", "v1")

    assert verdict("git commit --amend", repo) == BLOCKED


@pytest.mark.parametrize("branch", ["main", "develop"])
@pytest.mark.parametrize(
    "command", ["git commit --amend", "git commit --fixup HEAD", "git rebase -i HEAD~1"]
)
def test_main_and_develop_are_never_rewritten(repo: Path, branch: str, command: str) -> None:
    git(repo, "switch", "-q", branch)
    commit(repo, "not pushed")

    assert verdict(command, repo) == BLOCKED


def test_rebasing_another_branch_checks_that_branch(repo: Path) -> None:
    git(repo, "branch", "-f", "develop", "HEAD")
    git(repo, "branch", "other", "HEAD")

    assert verdict("git rebase origin/feature other", repo) == ALLOWED
    assert verdict("git rebase origin/develop other", repo) == BLOCKED
    assert verdict("git rebase origin/feature develop", repo) == BLOCKED


# --- Which repository, and which branch ------------------------------------------------------


def test_a_detached_head_cannot_be_rewritten(repo: Path) -> None:
    git(repo, "switch", "-q", "--detach")

    assert verdict("git commit --amend", repo) == BLOCKED
    assert verdict("git rebase -i HEAD~1", repo) == BLOCKED


def stop_a_rebase(repo: Path, base: str) -> None:
    """Leave a rebase of the current branch onto `base` stopped at its first commit."""
    subprocess.run(
        [
            *("git", "-c", "user.name=Test", "-c", "user.email=test@example.com", "rebase"),
            *("-q", "--keep-empty", "--force-rebase", "--exec", "false", base),
        ],
        cwd=repo,
        capture_output=True,
        check=False,
    )
    assert (repo / ".git" / "rebase-merge").is_dir()


def test_a_rebase_in_progress_can_go_on_or_stop(repo: Path) -> None:
    stop_a_rebase(repo, "origin/feature")

    for command in ("git rebase --continue", "git rebase --skip", "git commit --amend"):
        assert verdict(command, repo) == ALLOWED, command
    assert verdict("git rebase --abort", repo) == ALLOWED


def test_a_rebase_of_published_commits_can_only_be_aborted(repo: Path) -> None:
    stop_a_rebase(repo, "origin/develop")

    assert verdict("git rebase --continue", repo) == BLOCKED
    assert verdict("git rebase --abort", repo) == ALLOWED


def test_the_command_runs_in_the_payloads_directory_not_the_hooks_project(
    repo: Path, tmp_path: Path
) -> None:
    linked = tmp_path / "linked"
    git(repo, "worktree", "add", "-q", "-b", "lane", str(linked), "origin/feature")
    assert verdict("git commit --amend", linked) == BLOCKED  # its commit is pushed
    commit(linked, "local")

    assert verdict("git commit --amend", linked) == ALLOWED
    git(repo, "switch", "-q", "main")
    assert verdict("git commit --amend", linked) == ALLOWED
    assert verdict(f"git -C {linked} commit --amend", repo) == ALLOWED
    assert verdict(f"git -C {linked.parent} -C linked commit --amend", repo) == ALLOWED
    assert verdict(f"cd {linked} && git commit --amend", repo) == ALLOWED
    assert verdict(f"git -C {repo} commit --amend", linked) == BLOCKED
    assert verdict(f"cd {repo} && git commit --amend", linked) == BLOCKED
    assert verdict(f"(cd {linked}); git commit --amend", repo) == BLOCKED
    assert verdict(f"cd {linked} || true; git commit --amend", repo) == BLOCKED


@pytest.mark.parametrize(
    "command",
    [
        "git -C $DIR commit --amend",
        "git -C /no/such/folder commit --amend",
        "cd $DIR && git commit --amend",
        "git --git-dir=.git commit --amend",
        "GIT_DIR=.git git commit --amend",
        "export GIT_DIR=.git; git commit --amend",
        "git -c remote.origin.fetch= commit --amend",
        "git rebase $BASE",
        "git rebase HEAD~{1,3}",
        "git rebase no-such-branch",
        "git rebase --update-refs origin/feature",
        "git rebase --no-such-option origin/feature",
        "echo origin/feature | xargs git rebase",
        # What the hook reads now is not what the rewrite would find.
        "git switch main && git commit --amend",
        "git push && git commit --amend",
        "git fetch && git rebase origin/feature",
        "for i in 1 2; do git commit --amend; git push; done",
    ],
)
def test_a_rewrite_the_hook_cannot_check_is_blocked(repo: Path, command: str) -> None:
    assert verdict(command, repo) == BLOCKED


def test_a_rewrite_without_a_known_directory_is_blocked() -> None:
    assert verdict("git commit --amend", None) == BLOCKED


def test_a_remote_whose_branches_are_not_all_tracked_is_blocked(repo: Path) -> None:
    git(repo, "config", "remote.origin.fetch", "+refs/heads/main:refs/remotes/origin/main")

    assert verdict("git commit --amend", repo) == BLOCKED


def test_a_remote_never_fetched_is_blocked(repo: Path) -> None:
    git(repo, "remote", "add", "fork", "https://example.com/fork.git")

    assert verdict("git commit --amend", repo) == BLOCKED


def test_a_repo_with_no_remote_can_be_rewritten(tmp_path: Path) -> None:
    alone = init_repo(tmp_path / "alone")
    commit(alone, "start")
    git(alone, "switch", "-q", "-c", "topic")

    assert verdict("git commit --amend", alone) == ALLOWED


# --- Always blocked --------------------------------------------------------------------------


@pytest.mark.parametrize(
    "command",
    [
        "git push --force",
        "git push -f origin feature",
        "git push -uf origin feature",
        "git push --forc origin feature",
        "git push --force-with-lease origin feature",
        "git push --force-with-lease=feature origin feature",
        "git push --mirror",
        "git push --prune origin",
        "git push origin +feature",
        "git push origin +feature:feature",
        "git -C . push --force",
        "git add . && git push -f",
        "bash -c 'git push -f'",
        "python3 -c \"import os; os.system('git push --force')\"",
        "find . -name x -exec git push --force \\;",
        "git push origin \\\n  --force",
        "git rebase -x 'git push -f' origin/feature",
        "git push origin --delete main",
        "git push -d origin feature develop",
        "git push --delete origin refs/heads/main",
        "git push origin :main",
        "git push origin :refs/heads/develop",
        "git push origin --delete $BRANCH",
        "git push origin :refs/tags/v0.0.4",
        "git reset --hard",
        "git reset --hard HEAD~1",
        "git reset --har HEAD~1",
        "git filter-branch --all",
        "git filter-repo --path x",
        "git replace HEAD HEAD~1",
        "git merge --squash feature",
        "git pull --rebase",
        "git pull -r",
        "git config pull.rebase true",
        "git flow feature finish -S x",
        "gh pr merge 3 --squash",
        "gh pr merge 3 -r",
        "gh pr -R o/r merge 3 --rebase",
        "bash -c 'gh pr merge 3 --squash'",
        "git submodule foreach 'git reset --hard'",
        'echo "a << b"\ngit push -f',
    ],
)
def test_destructive_commands_stay_blocked(repo: Path, command: str) -> None:
    assert verdict(command, repo) == BLOCKED


@pytest.mark.parametrize(
    "command",
    [
        "git push",
        "git push -u origin feature",
        "git push origin feature:feature",
        "git push origin --delete feature",
        "git push origin :feature",
        "git push origin main",
        "git reset --soft HEAD~1",
        "git pull --ff-only",
        "git pull --rebase=false",
        "git merge --no-ff develop",
        "git revert HEAD",
        "gh pr merge 3 --merge",
        "gh pr view 3",
    ],
)
def test_ordinary_commands_pass(repo: Path, command: str) -> None:
    assert verdict(command, repo) == ALLOWED


@pytest.mark.parametrize(
    "command",
    [
        "git commit -m 'Allow git rebase and git push --force notes'",
        "git commit -m 'Explain why; git push -f && git reset --hard stay blocked'",
        "git commit -F - <<'MSG'\nGuard git\n\ngit rebase origin/develop\ngit push --force\nMSG",
        "git commit -m \"$(cat <<'MSG'\nNever run git reset --hard\nMSG\n)\"",
        "gh issue create --title x --body 'git push --force is blocked'",
        "grep -rn 'git rebase' .claude",
        "echo 'git push -f'",
        "cat > notes.md <<'EOF'\ngit filter-branch rewrites history\nEOF",
    ],
)
def test_text_that_only_mentions_a_command_passes(repo: Path, command: str) -> None:
    git(repo, "switch", "-q", "main")

    assert verdict(command, repo) == ALLOWED
