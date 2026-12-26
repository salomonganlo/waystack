"""The PreToolUse hook that keeps git history as it is (ADR 0001, #256)."""

import contextlib
import importlib.util
import io
import json
from dataclasses import dataclass
from types import ModuleType

import pytest

from app.config import PROJECT_ROOT

HOOKS = PROJECT_ROOT / ".claude" / "hooks"
BLOCKED, ALLOWED = 2, 0


def load_guard() -> ModuleType:
    spec = importlib.util.spec_from_file_location("guard_git", HOOKS / "guard_git.py")
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


guard = load_guard()


@dataclass
class Result:
    returncode: int
    stderr: str


def run_hook(command: str) -> Result:
    """Run the hook in this process: starting Python for each case takes most of the time."""
    payload: dict[str, object] = {"tool_name": "Bash", "tool_input": {"command": command}}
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


def verdict(command: str) -> int:
    result = run_hook(command)
    assert "could not parse" not in result.stderr, result.stderr
    return result.returncode


@pytest.mark.parametrize(
    "command",
    [
        "git commit --amend",
        "git commit --amend --no-edit",
        "git commit --am --no-edit",
        "git add . && git commit --amend --no-edit",
        "git commit --fixup HEAD~1",
        "git commit --fixup=amend:HEAD",
        "git commit --squash=HEAD -m x",
        "git -C ../other commit --amend",
        "cd ../other && git commit --amend",
        "GIT_DIR=.git git commit --amend",
        "for i in 1 2; do git commit --amend; done",
        "git rebase",
        "git rebase -i HEAD~2",
        "git rebase --continue",
        "git rebase --onto origin/develop HEAD~3 feature",
        "GIT_SEQUENCE_EDITOR=: git rebase -i --autosquash HEAD~2 2>&1 | tail -5",
        "bash -c 'git rebase origin/develop'",
        "eval git rebase origin/develop",
        "sh <<'EOF'\ngit rebase origin/develop\nEOF",
        "echo 'git rebase origin/develop' | bash",
        "echo origin/develop | xargs git rebase",
        "echo $(git rebase origin/develop)",
        "cat <<EOF\n$(git rebase origin/develop)\nEOF",
        "git \\\n  rebase origin/develop",
        "timeout 9 git rebase origin/develop",
        "if true; then git rebase origin/develop; fi",
    ],
)
def test_amend_and_rebase_are_always_blocked(command: str) -> None:
    assert verdict(command) == BLOCKED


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
        "git push origin --delete feature",
        "git push origin :feature",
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
def test_destructive_commands_stay_blocked(command: str) -> None:
    assert verdict(command) == BLOCKED


@pytest.mark.parametrize(
    "command",
    [
        "git push",
        "git push -u origin feature",
        "git push origin feature:feature",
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
def test_ordinary_commands_pass(command: str) -> None:
    assert verdict(command) == ALLOWED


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
def test_text_that_only_mentions_a_command_passes(command: str) -> None:
    assert verdict(command) == ALLOWED


@pytest.mark.parametrize(
    "command",
    [
        "gh pr merge 3 --merge --delete-branch",
        "gh pr merge 3 --delete-branch=true",
        "gh pr merge 3 -d",
        "gh pr merge -md 3",
        "gh pr merge 3 -d=true --merge",
        "gh -R o/r pr merge 3 -m -d",
        "bash -c 'gh pr merge 3 --merge -d'",
        "python3 -c \"import os; os.system('gh pr merge 3 -d')\"",
        "gh pr merge 3 --auto --squash",
        "gh pr merge 3 --rebase=true",
        "gh pr merge 3 -s=true",
        "gh pr merge -sd 3",
        "echo 3 | xargs gh pr merge --squash",
        "python3 -c \"import os; os.system('gh pr merge 3 -s')\"",
        "gh api -X DELETE repos/o/r/git/refs/heads/feature",
        "gh api --method DELETE /repos/{owner}/{repo}/git/refs/tags/v0.0.4",
        "gh api repos/o/r/git/refs/heads/x --method=delete",
        "gh api -XDELETE https://api.github.com/repos/o/r/git/refs/heads/x",
        "gh api -iX DELETE repos/o/r/git/refs/heads/x",
        "gh api -X DELETE repos/o/r",
        "gh api -X PATCH repos/o/r/git/refs/heads/main -f sha=abc -F force=true",
        "gh api graphql -f query='mutation { deleteRef(input: {refId: \"x\"}) { x } }'",
        "gh api -X PUT repos/o/r/pulls/3/merge -f merge_method=squash",
        "gh api -X PUT repos/o/r/pulls/3/merge -fmerge_method=rebase",
        "gh api -X PUT repos/o/r/pulls/3/merge --field=merge_method=squash",
        "gh api -X PUT repos/o/r/pulls/3/merge --raw-field merge_method=rebase",
        "gh api -X PUT 'repos/o/r/pulls/3/merge?merge_method=squash'",
        'gh api -X PUT repos/o/r/pulls/3/merge --input - <<\'E\'\n{"merge_method": "squash"}\nE',
        'echo \'{"merge_method":"rebase"}\' | gh api -X PUT repos/o/r/pulls/3/merge --input -',
        "gh api graphql -f query='mutation { mergePullRequest(input: {mergeMethod: SQUASH}) }'",
        "find . -name x -exec gh api -X DELETE repos/o/r/git/refs/heads/x \\;",
        "gh pr close 3 --delete-branch",
        "gh pr close 3 -d",
        "gh pr close -c 'Not needed' -d 3",
        "gh repo edit --delete-branch-on-merge",
        "gh repo edit o/r --delete-branch-on-merge=true",
        "gh repo edit o/r --delete-branch-on-merge=1",
        "gh repo edit o/r --delete-branch-on-merge=t",
        "gh repo edit o/r --delete-branch-on-merge=TRUE",
        "gh api -X PATCH repos/o/r -F delete_branch_on_merge=true",
        "git config core.hooksPath /dev/null",
        "git config core.hookspath ''",
        "git config --local core.hooksPath hooks",
        "git config --replace-all core.hooksPath x",
        "git config set core.hooksPath x",
        "git config --unset core.hooksPath",
        "git config --unset-all core.hooksPath",
        "git config unset core.hooksPath",
        "git config --remove-section core",
        "git -C ../x config --global core.hooksPath x",
        "git -c core.hooksPath=/dev/null commit -m x",
        "git -c core.hooksPath=/srv/x/.githooks commit -m x",
        "git -c core.hooksPath=$S/checkout/.githooks commit --no-edit",
        "git config core.hooksPath /srv/x/.githooks",
        "git config core.hooksPath ./.githooks",
        "git --config-env=core.hooksPath=X commit -m x",
        "git --config-env core.hooksPath=X push",
        "GIT_CONFIG_COUNT=1 GIT_CONFIG_KEY_0=core.hooksPath GIT_CONFIG_VALUE_0=/x git commit -m x",
        "env GIT_CONFIG_KEY_0=core.hookspath git push",
        "export GIT_CONFIG_KEY_1=core.hooksPath; git push",
        "git commit --no-verify -m x",
        "git commit -m x --no-verif",
        "git commit -n -m x",
        "git commit -nm x",
        "git commit -anm x",
        "git add . && git commit -m 'x' -n",
        "python3 -c \"import os; os.system('git commit --no-verify -m x')\"",
        "python3 -c \"import os; os.system('git config --unset core.hooksPath')\"",
        "gh release delete v0.0.4 --cleanup-tag",
        "gh release delete v0.0.4 --yes --cleanup-tag=true",
        "gh repo delete o/r --yes",
        "gh repo delete",
        "python3 -c \"import os; os.system('gh repo delete o/r --yes')\"",
        "git push --no-verify",
        "git push origin feature --no-verify",
        "git push --no-verif origin feature",
        "git -c core.hooksPath=/dev/null push origin feature",
        "bash -c 'git push --no-verify'",
        "python3 -c \"import os; os.system('git push --no-verify')\"",
    ],
)
def test_ways_around_the_branch_tag_and_push_rules_are_blocked(command: str) -> None:
    assert verdict(command) == BLOCKED


@pytest.mark.parametrize(
    "command",
    [
        "gh pr merge 3 --merge",
        "gh pr merge 3 -m --subject 'Release'",
        "gh pr create --base develop --draft",
        "gh api repos/o/r/git/refs/heads/main",
        "gh api -X DELETE repos/o/r/issues/comments/5",
        "gh api -X POST repos/o/r/git/refs -f ref=refs/heads/x -f sha=abc",
        "gh api -X PUT repos/o/r/pulls/3/merge -f merge_method=merge",
        "gh api repos/o/r/issues/3/comments -f body='Never use merge_method=squash or deleteRef'",
        "gh release delete v0.0.4-draft",
        "gh release view v0.0.4",
        "gh repo view",
        "git push --dry-run",
        "git push --verbose",
        "git config core.hooksPath .githooks",
        "git -c core.hooksPath=.githooks commit -m x",
        "GIT_CONFIG_COUNT=1 GIT_CONFIG_KEY_0=pull.ff GIT_CONFIG_VALUE_0=only git pull",
        "git commit -m '--no-verify is not allowed'",
        "git commit -m -n",
        "git commit -am 'x' --verbose",
        "git commit -mno-news",
        "git commit -F -n",
        "git log -n 3",
        "git clean -n",
        "git merge -n develop",
        "git config set core.hooksPath .githooks",
        "git config core.hooksPath",
        "git config --get core.hooksPath",
        "git config get core.hooksPath",
        "git config --list",
        "git config pull.ff only",
        "gh pr close 3 --comment 'Done in #4'",
        "gh repo edit --delete-branch-on-merge=false",
        "gh repo edit --description 'x'",
        "gh issue create --title x --body 'gh repo delete and git push --no-verify are blocked'",
    ],
)
def test_the_ordinary_use_of_the_same_commands_passes(command: str) -> None:
    assert verdict(command) == ALLOWED


def test_a_quoted_heredoc_mark_does_not_hide_the_next_lines() -> None:
    assert verdict("grep -n '<<EOF' x\ngit rebase main\nEOF") == BLOCKED
    assert verdict("cat <<'EOF'\ngit rebase main\nEOF") == ALLOWED
