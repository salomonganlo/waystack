#!/usr/bin/env python3
"""PreToolUse guard on Bash: published git history stays as it is (ADR 0001).

Always blocked: force and mirror pushes, pushes that delete `main`, `develop` or a tag,
`reset --hard`, `filter-branch`, `filter-repo`, `replace`, `pull --rebase`, `merge --squash`,
rebase settings, and squash or rebase merges on GitHub.

`commit --amend`, `commit --fixup`/`--squash` and `rebase` pass only when the hook can tell that
the branch is not `main` or `develop` and that every commit they rewrite is on no remote (nor in
a tag). It reads the repository the command runs in: the payload's `cwd`, then `cd` and `git -C`.
Whatever it cannot determine is blocked: a detached HEAD (except during a rebase), a path or a
revision with a variable, an unknown rebase option, a remote whose branches are not all tracked,
or an earlier command in the same call that moves branches (`git push && git commit --amend`).

Only real command words count (see `_shell.py`): commit messages, quoted text and heredoc bodies
are data. A command the parser cannot follow (`python -c`, `find -exec`) is searched as text.
Out of scope: git aliases, script files, and pushes the tracking refs do not show (to a URL, or
from another clone since the last fetch).
"""

from __future__ import annotations

import json
import re
import subprocess
import sys
from collections.abc import Iterator
from dataclasses import dataclass, replace
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _shell import (
    HEREDOC_WORD,
    PLACEHOLDER,
    SHELLS,
    basename,
    fold_heredocs,
    heredoc_body,
    nested_script,
    positional,
    restore,
    segments,
    standard_input,
    substitutions,
    unwrap,
)

PROTECTED = {"main", "develop"}
# Commands whose arguments and heredocs are text, never commands to run.
DATA_COMMANDS = {
    "git", "gh", "echo", "printf", "cat", "tee", "grep", "egrep", "fgrep", "rg", "head", "tail",
    "sed", "jq", "ls", "diff", "wc", "sort",
}  # fmt: skip
LOOPS = {"for", "while", "until", "do"}
GIT_OPTION = r"(?:\s+-(?:[Cc]\s+)?\S+)*"
REWRITE_TEXT = re.compile(
    rf"\bgit{GIT_OPTION}\s+(?:rebase|filter-branch|filter-repo)\b"
    rf"|\bgit{GIT_OPTION}\s+commit\b[^;&|\n]*\s--amend\b"
    rf"|\bgit{GIT_OPTION}\s+reset\b[^;&|\n]*\s--hard\b"
    rf"|\bgit{GIT_OPTION}\s+push\b[^;&|\n]*(?:--force|--mirror|--delete|\s-[fd]\b|\s\+\S)"
    r"|\bgh\s+pr\s+merge\b[^;&|\n]*\s--(?:squash|rebase)\b"
)
GIT_VALUE_OPTIONS = {"-C", "-c", "--git-dir", "--work-tree", "--namespace", "--config-env"}
PUSH_VALUE_OPTIONS = {"-o", "--push-option", "--repo", "--receive-pack", "--exec"}
# Settings that `git -c` may give a rewrite: none changes which commits it rewrites.
HARMLESS_SETTING = re.compile(r"(?i)(core|sequence)\.editor=|user\.|commit\.gpgsign=|color\.|advice\.")
HARMLESS_VARIABLE = re.compile(r"GIT_(SEQUENCE_)?EDITOR$|GIT_(AUTHOR|COMMITTER)_|GIT_PAGER$")
# Git commands that leave the branch, its upstream and the remote refs alone, except that
# `commit` adds commits that are on no remote.
KEEP_REFS = {"add", "commit", "diff", "log", "ls-files", "mv", "restore", "rev-parse", "rm", "show",
             "status"}  # fmt: skip
# A path or revision the shell passes on as it is typed: no variable, glob, brace list or `~/`.
LITERAL = re.compile(r"(?!~)(?!.*\{[^}]*[,.])[^$`*?\[\]\x00\x01]+")

REBASE_STATE = {"--continue", "--skip"}
REBASE_STOP = {"--abort", "--quit", "--show-current-patch"}
REBASE_VALUE_OPTIONS = {
    "--onto", "-x", "--exec", "-s", "--strategy", "-X", "--strategy-option", "--empty",
    "--whitespace",
}  # fmt: skip
REBASE_FLAGS = {
    "-i", "--interactive", "--autosquash", "--no-autosquash", "--autostash", "--no-autostash",
    "--keep-base", "--root", "-r", "--rebase-merges", "--no-rebase-merges", "--fork-point",
    "--no-fork-point", "-v", "--verbose", "-q", "--quiet", "--stat", "-n", "--no-stat", "-m",
    "--merge", "--apply", "-f", "--force-rebase", "--no-ff", "--signoff", "--keep-empty",
    "--no-keep-empty", "--reapply-cherry-picks", "--no-reapply-cherry-picks", "--reset-author-date",
    "--ignore-date", "--committer-date-is-author-date", "--ignore-whitespace", "--no-gpg-sign",
    "--no-update-refs",
}  # fmt: skip
ALL_BRANCHES = re.compile(r"\+?refs/heads/\*:refs/remotes/[^*]+/\*")


class Undetermined(Exception):
    """The hook cannot tell what a rewrite would touch."""


def block(reason: str) -> None:
    print(
        f"Blocked by guard_git: {reason}. Published history stays as it is. Amend and rebase "
        "only work on commits that are on no remote, never on main or develop; otherwise make a "
        "new commit, or undo one with `git revert`.",
        file=sys.stderr,
    )
    sys.exit(2)


def long_option(arg: str, name: str, shortest: int) -> bool:
    """Whether `arg` is `--name`, `--name=value` or an abbreviation git accepts for it."""
    word = arg.split("=", 1)[0]
    return len(word) >= shortest and name.startswith(word)


def short_flag(arg: str, letter: str) -> bool:
    """Whether `arg` is `-x`, alone or bundled (`-ux`)."""
    return bool(re.fullmatch(r"-[A-Za-z]+", arg)) and letter in arg


# --- The repository a rewrite runs in --------------------------------------------------------


@dataclass(frozen=True)
class Repo:
    path: Path

    def git(self, *args: str) -> str:
        """The output of a read-only git command; raises Undetermined when it fails."""
        try:
            done = subprocess.run(
                ["git", *args], cwd=self.path, capture_output=True, text=True, timeout=10,
                check=False,
            )  # fmt: skip
        except (OSError, subprocess.SubprocessError) as error:
            raise Undetermined(f"git cannot run in {self.path}") from error
        if done.returncode != 0:
            raise Undetermined(f"`git {args[0]}` cannot read {' '.join(args[1:])}")
        return done.stdout.strip()

    def test(self, *args: str) -> bool:
        try:
            self.git(*args)
        except Undetermined:
            return False
        return True

    def commit(self, revision: str) -> str:
        """The hash of the commit that `revision`, a literal from the command, names."""
        if not LITERAL.fullmatch(revision) or revision.startswith("-") and revision != "-":
            raise Undetermined(f"the revision {revision!r} is not a plain one")
        name = "@{-1}" if revision == "-" else revision
        return self.git("rev-parse", "--verify", "--quiet", f"{name}^{{commit}}")

    def rebase_state(self) -> Path | None:
        """The folder of the rebase in progress, if there is one."""
        for name in ("rebase-merge", "rebase-apply"):
            folder = self.path / self.git("rev-parse", "--git-path", name)
            if (folder / "head-name").is_file():
                return folder
        return None

    def branch(self) -> str:
        """The branch being worked on; during a rebase, the one being rebased."""
        state = self.rebase_state()
        if state:
            ref = (state / "head-name").read_text(encoding="utf-8").strip()
        elif self.test("symbolic-ref", "--quiet", "HEAD"):
            ref = self.git("symbolic-ref", "--quiet", "HEAD")
        else:
            ref = ""
        if not ref.startswith("refs/heads/"):
            raise Undetermined("HEAD is detached, so there is no branch to check")
        return ref.removeprefix("refs/heads/")

    def check_remotes(self) -> None:
        """Raise unless the tracking refs show every branch of every remote."""
        for remote in self.git("remote").split():
            if not self.test("config", "--get-all", f"remote.{remote}.fetch"):
                raise Undetermined(f"the branches of the remote {remote} are not tracked")
            specs = self.git("config", "--get-all", f"remote.{remote}.fetch").split()
            tracked = any(ALL_BRANCHES.fullmatch(spec) for spec in specs)
            if not tracked or any(spec.startswith("^") for spec in specs):
                raise Undetermined(f"not every branch of the remote {remote} is tracked")
            if not self.git("for-each-ref", "--count=1", f"refs/remotes/{remote}/"):
                raise Undetermined(f"the remote {remote} was never fetched")

    def check_unpublished(self, *revisions: str) -> None:
        """Block when a commit of the range `revisions` is on a remote or in a tag."""
        self.check_remotes()
        count = ("rev-list", "--count", *revisions)
        if self.git(*count) != self.git(*count, "--not", "--remotes", "--tags"):
            block("it would rewrite a commit that is already on a remote (or tagged)")


def check_branch(branch: str) -> None:
    if branch in PROTECTED:
        block(f"it would rewrite `{branch}`")


def check_commit(repo: Repo, args: list[str]) -> None:
    """`commit --amend` replaces HEAD; a fixup marks its target for a later autosquash."""
    targets = []
    for i, arg in enumerate(args):
        if long_option(arg, "--amend", 4):
            targets.append("HEAD")
        elif long_option(arg, "--fixup", 4) or long_option(arg, "--squash", 4):
            value = arg.split("=", 1)[1] if "=" in arg else " ".join(args[i + 1 : i + 2])
            targets.append(re.sub(r"^(amend|reword):", "", value))
    check_branch(repo.branch())
    for target in targets:
        repo.check_unpublished(f"{repo.commit(target)}^!")


def rebase_arguments(args: list[str]) -> tuple[set[str], dict[str, list[str]], list[str]]:
    """The flags, the options with their values and the operands of a rebase; raises on an
    option the hook does not know."""
    flags: set[str] = set()
    values: dict[str, list[str]] = {}
    operands: list[str] = []
    words = iter(args)
    for word in words:
        name, equals, value = word.partition("=")
        if word == "-" or not word.startswith("-"):
            operands.append(word)
        elif name in REBASE_VALUE_OPTIONS:
            values.setdefault(name, []).append(value if equals else next(words, ""))
        elif word in REBASE_FLAGS | REBASE_STATE or name == "--rebase-merges":
            flags.add(name)
        else:
            raise Undetermined(f"the hook does not know the rebase option {word!r}")
    return flags, values, operands


def check_rebase(repo: Repo, args: list[str]) -> None:
    flags, values, operands = rebase_arguments(args)
    current = repo.branch()
    check_branch(current)
    state = repo.rebase_state()
    if state:
        onto, head = ((state / name).read_text("utf-8").strip() for name in ("onto", "orig-head"))
        repo.check_unpublished(head, f"^{onto}")
        return
    if REBASE_STATE & flags:
        raise Undetermined("no rebase is in progress")
    if repo.test("config", "--type=bool", "--get", "rebase.updateRefs") and (
        repo.git("config", "--type=bool", "--get", "rebase.updateRefs") == "true"
    ):
        raise Undetermined("the setting rebase.updateRefs moves other branches too")
    upstream = None if "--root" in flags else operands.pop(0) if operands else "@{upstream}"
    if len(operands) > 1:
        raise Undetermined("the rebase has too many arguments")
    if operands:  # git switches to this branch first
        current = operands[0].removeprefix("refs/heads/")
        check_branch(current)
        repo.git("show-ref", "--verify", f"refs/heads/{current}")
    head = repo.commit(f"refs/heads/{current}")
    if upstream is None:
        base = None
        repo.check_unpublished(head)
    else:
        base = (
            repo.git("rev-parse", "--verify", "--quiet", "@{upstream}^{commit}")
            if upstream == "@{upstream}"
            else repo.commit(upstream)
        )
        repo.check_unpublished(head, f"^{base}")
    if "--onto" in values:
        base = repo.commit(values["--onto"][-1])
    elif "--keep-base" in flags and base:
        base = repo.git("merge-base", base, head)
    # `--onto` can also drop commits: the branch must keep what its remote copies have.
    copies = repo.git("for-each-ref", "--format=%(refname)", "refs/remotes")
    for ref in copies.splitlines():
        if ref.split("/", 3)[3] == current and not (
            base and repo.test("merge-base", "--is-ancestor", ref, base)
        ):
            block("it would drop commits that the branch already has on a remote")


# --- The command ------------------------------------------------------------------------------


@dataclass
class Shared:
    """What the nested commands of one Bash call share."""

    unclear: str = ""  # why a rewrite after this point cannot be checked


@dataclass(frozen=True)
class Context:
    """Where a command runs: every directory it may be in, none when that is unknown."""

    folders: tuple[Path, ...]
    shared: Shared
    fed_by_xargs: bool = False


def change_folder(context: Context, args: list[str], *, certain: bool) -> Context:
    """The context after `cd`. Unless it surely ran in this shell, the old folder stays possible."""
    if len(args) != 1 or args[0].startswith("-") or not LITERAL.fullmatch(args[0]):
        context.shared.unclear = "it runs after a `cd` the hook cannot follow"
        return context
    moved = tuple(folder / args[0] for folder in context.folders)
    return replace(context, folders=moved if certain else (*context.folders, *moved))


def git_command(args: list[str]) -> tuple[list[tuple[str, str]], str, list[str]]:
    """The global options (with their values), the subcommand and its arguments."""
    options: list[tuple[str, str]] = []
    i = 0
    while i < len(args) and args[i].startswith("-"):
        if args[i] in GIT_VALUE_OPTIONS:
            options.append((args[i], args[i + 1] if i + 1 < len(args) else ""))
            i += 2
        else:
            name, _, value = args[i].partition("=")
            options.append((name, value))
            i += 1
    return options, args[i] if i < len(args) else "", args[i + 1 :]


def repositories(context: Context, options: list[tuple[str, str]]) -> Iterator[Repo]:
    """The repository in each directory the git command may run in."""
    if context.shared.unclear:
        raise Undetermined(context.shared.unclear)
    if context.fed_by_xargs:
        raise Undetermined("xargs adds arguments the hook cannot see")
    if not context.folders:
        raise Undetermined("the hook was not told the working directory")
    for name, value in options:
        if name == "-C" and LITERAL.fullmatch(value):
            continue
        if name == "-c" and HARMLESS_SETTING.match(value):
            continue
        if name not in {"--no-pager", "-P"}:
            raise Undetermined(f"the hook cannot follow `git {name} {value}`")
    for folder in context.folders:
        for name, value in options:
            folder = folder / value if name == "-C" else folder
        yield Repo(folder)


def check_push(args: list[str], *, fed_by_xargs: bool) -> None:
    deletes = False
    for arg in args:
        if (
            any(long_option(arg, name, 4) for name in ("--force", "--mirror", "--prune"))
            or arg.startswith(("--force-with-lease", "--force-if-includes", "+"))
            or short_flag(arg, "f")
        ):
            block("a force, mirror or prune push can remove published commits")
        deletes |= long_option(arg, "--delete", 4) or short_flag(arg, "d")
    refs = positional(args, PUSH_VALUE_OPTIONS)
    deleted = refs if deletes else [ref[1:] for ref in refs if len(ref) > 1 and ref[0] == ":"]
    for ref in deleted:
        if ref.startswith("refs/tags/") or not LITERAL.fullmatch(ref):
            block(f"the push would delete {ref!r}, a tag or a name the hook cannot read")
        if ref.removeprefix("refs/").removeprefix("heads/") in PROTECTED:
            block(f"the push would delete `{ref}`")
    if deletes and fed_by_xargs:
        block("the push would delete branches the hook cannot see")


def check_git(args: list[str], context: Context) -> None:
    options, sub, rest = git_command(args)
    if any(name == "-c" and value.lower().startswith("alias.") for name, value in options):
        block("an alias given with `git -c` hides the command it runs")
    if sub in {"filter-branch", "filter-repo", "replace"}:
        block(f"`git {sub}` rewrites history")
    if sub == "pull" and any(
        arg == "-r"
        or (long_option(arg, "--rebase", 4) and arg.partition("=")[2] not in {"false", "no"})
        for arg in rest
    ):
        block("`git pull --rebase` rewrites commits the hook cannot check first")
    if sub == "reset" and any(long_option(arg, "--hard", 3) for arg in rest):
        block("`git reset --hard` can drop commits and uncommitted work")
    if sub == "merge" and any(long_option(arg, "--squash", 4) for arg in rest):
        block("squash merges lose the commit trail")
    if sub == "push":
        check_push(rest, fed_by_xargs=context.fed_by_xargs)
    if sub == "config" and any(re.search(r"(?i)rebase|autosquash", arg) for arg in rest):
        block("it changes rebase settings")
    if sub == "flow" and ({"-S", "--squash", "-r", "--rebase"} & set(rest) or "rebase" in rest):
        block("git-flow squash or rebase")
    if sub in {"submodule", "bisect"} and REWRITE_TEXT.search(" ".join(rest)):
        block(f"`git {sub}` runs a history-rewriting command")
    rewrites = sub == "commit" and any(
        long_option(arg, name, 4) for arg in rest for name in ("--amend", "--fixup", "--squash")
    )
    if sub == "rebase":
        for i, arg in enumerate(rest):  # the commands it runs after each commit
            if arg in {"-x", "--exec"}:
                check(" ".join(rest[i + 1 : i + 2]), context)
            elif arg.startswith("--exec="):
                check(arg.removeprefix("--exec="), context)
        rewrites = not REBASE_STOP & set(rest)
    if rewrites:
        try:
            for repo in repositories(context, options):
                (check_rebase if sub == "rebase" else check_commit)(repo, rest)
        except Undetermined as reason:
            block(f"the hook cannot tell which commits `git {sub}` would rewrite: {reason}")
    if sub not in KEEP_REFS:
        context.shared.unclear = f"`git {sub}` runs before it; make the rewrite its own command"


def check_gh(args: list[str], context: Context) -> None:
    words = positional(args, {"-R", "--repo"})
    if words[:2] == ["pr", "merge"] and any(
        long_option(arg, "--squash", 3)
        or long_option(arg, "--rebase", 4)
        or short_flag(arg, "s")
        or short_flag(arg, "r")
        for arg in args
    ):
        block("squash or rebase merge on GitHub")
    context.shared.unclear = "`gh` runs before it; make the rewrite its own command"


def check(cmd: str, context: Context) -> Context:
    """Block `cmd` when a command in it rewrites published history. Returns the context after it."""
    joined = cmd.replace("\\\n", "")
    if joined != cmd:  # continued lines; the text is checked both ways, as `\\` may be literal
        check(joined, context)
    folded = fold_heredocs(cmd)
    for match in HEREDOC_WORD.finditer(folded):
        body = heredoc_body(match[0]) or ""
        if match[1]:  # an unquoted delimiter: the shell runs the substitutions of the body
            for command in substitutions(re.sub(r"['\"#]", " ", body))[1]:
                check(command, context)
        if match[2]:  # perhaps no heredoc at all: the lines after it are commands
            check(body, context)
    text, inner = substitutions(folded)
    try:
        commands = segments(text, strict=True)
    except ValueError:
        if REWRITE_TEXT.search(cmd):
            block("the quotes of a command that names a history rewrite cannot be parsed")
        commands = segments(text)
    straight = {operator for operator, _ in commands} <= {"", "&&"} and "(" not in text
    producer: list[str] = []
    for operator, toks in commands:
        for token in toks:
            for index in PLACEHOLDER.findall(token):
                check(inner[int(index)], context)
        if toks[0] in LOOPS:
            context.shared.unclear = "it runs in a loop"
        toks = [restore(token, inner) for token in toks]
        prefix, rest = unwrap(toks)
        for name in prefix.assigned:
            if name.startswith("GIT_") and not HARMLESS_VARIABLE.match(name):
                context.shared.unclear = f"{name} changes the repository or settings git uses"
        piped, producer = (producer if operator in {"|", "|&"} else []), rest
        if not rest:
            continue
        head = basename(rest[0])
        wrappers = {basename(tok) for tok in toks[: len(toks) - len(rest)]}
        here = replace(context, fed_by_xargs=context.fed_by_xargs or "xargs" in wrappers)
        script = nested_script(rest, piped)
        words = standard_input(rest)[0]
        if script is not None:
            after = check(script, here)
            context = after if head == "eval" else context
        elif head in {"cd", "pushd", "popd"}:
            context = change_folder(
                context, words[1:] if head == "cd" else [], certain=straight and toks == rest
            )
        elif head == "git":
            check_git(words[1:], here)
        elif head == "gh":
            check_gh(words[1:], here)
        elif head not in DATA_COMMANDS | SHELLS:
            fed = [heredoc_body(tok) or tok for tok in rest]
            if REWRITE_TEXT.search(" ".join(fed)):
                block(f"`{head}` runs text that names a history-rewriting command")
    return context


def main() -> None:
    try:
        data = json.load(sys.stdin)
    except json.JSONDecodeError:
        sys.exit(0)
    try:
        if data.get("tool_name") != "Bash":
            sys.exit(0)
        cwd = data.get("cwd")
        folders = (Path(cwd),) if cwd else ()
        check((data.get("tool_input") or {}).get("command", ""), Context(folders, Shared()))
    except Exception as error:  # a guard that crashes must not let the command through
        print(
            f"Blocked by guard_git: it could not parse the command ({error!r}). Simplify the "
            "command, or report it.",
            file=sys.stderr,
        )
        sys.exit(2)
    sys.exit(0)


if __name__ == "__main__":
    main()
