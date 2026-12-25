#!/usr/bin/env python3
"""PreToolUse guard on Bash: git history stays as it is.

Blocked, on every branch and whether or not the commits are pushed: `rebase`, `commit --amend`,
`commit --fixup`/`--squash`, `reset --hard`, `filter-branch`, `filter-repo`, `replace`,
`pull --rebase`, `merge --squash`, rebase settings, force and mirror pushes, pushes that delete
a branch or a tag, and squash or rebase merges on GitHub.

Only real command words count (see `_shell.py`): commit messages, quoted text and heredoc bodies
are data. A command the parser cannot follow (`python -c`, `find -exec`) is searched as text.
Out of scope: git aliases already in the config, and script files.
"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _shell import (
    HEREDOC_WORD,
    PIPE,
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

# Commands whose arguments and heredocs are text, never commands to run.
DATA_COMMANDS = {
    "git", "gh", "echo", "printf", "cat", "tee", "grep", "egrep", "fgrep", "rg", "head", "tail",
    "sed", "jq", "ls", "diff", "wc", "sort",
}  # fmt: skip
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


def block(reason: str) -> None:
    print(
        f"Blocked by guard_git: {reason}. History stays as it is (no squash, rebase, amend or "
        "force-push). Make a new commit instead; for a wrong commit use `git revert`.",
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


def check_push(args: list[str]) -> None:
    for arg in args:
        if (
            any(long_option(arg, name, 4) for name in ("--force", "--mirror", "--prune"))
            or arg.startswith(("--force-with-lease", "--force-if-includes", "+"))
            or short_flag(arg, "f")
        ):
            block("a force, mirror or prune push can remove published commits")
        if long_option(arg, "--delete", 4) or short_flag(arg, "d"):
            block("the push would delete a branch or a tag")
    if any(len(ref) > 1 and ref[0] == ":" for ref in positional(args, PUSH_VALUE_OPTIONS)):
        block("the push would delete a branch or a tag")


def check_git(args: list[str]) -> None:
    options, sub, rest = git_command(args)
    if any(name == "-c" and value.lower().startswith("alias.") for name, value in options):
        block("an alias given with `git -c` hides the command it runs")
    if sub in {"rebase", "filter-branch", "filter-repo", "replace"}:
        block(f"`git {sub}` rewrites history")
    if sub == "commit" and any(
        long_option(arg, name, 4) for arg in rest for name in ("--amend", "--fixup", "--squash")
    ):
        block("amending or fixup commits rewrite history")
    if sub == "pull" and any(
        arg == "-r"
        or (long_option(arg, "--rebase", 4) and arg.partition("=")[2] not in {"false", "no"})
        for arg in rest
    ):
        block("`git pull --rebase` rewrites local commits")
    if sub == "reset" and any(long_option(arg, "--hard", 3) for arg in rest):
        block("`git reset --hard` can drop commits and uncommitted work")
    if sub == "merge" and any(long_option(arg, "--squash", 4) for arg in rest):
        block("squash merges lose the commit trail")
    if sub == "push":
        check_push(rest)
    if sub == "config" and any(re.search(r"(?i)rebase|autosquash", arg) for arg in rest):
        block("it changes rebase settings")
    if sub == "flow" and ({"-S", "--squash", "-r", "--rebase"} & set(rest) or "rebase" in rest):
        block("git-flow squash or rebase")
    if sub in {"submodule", "bisect"} and REWRITE_TEXT.search(" ".join(rest)):
        block(f"`git {sub}` runs a history-rewriting command")


def check_gh(args: list[str]) -> None:
    words = positional(args, {"-R", "--repo"})
    if words[:2] == ["pr", "merge"] and any(
        long_option(arg, "--squash", 3)
        or long_option(arg, "--rebase", 4)
        or short_flag(arg, "s")
        or short_flag(arg, "r")
        for arg in args
    ):
        block("squash or rebase merge on GitHub")


def check(cmd: str) -> None:
    """Block `cmd` when a command in it rewrites history."""
    joined = cmd.replace("\\\n", "")
    if joined != cmd:  # continued lines; the text is checked both ways, as `\\` may be literal
        check(joined)
    folded = fold_heredocs(cmd)
    for match in HEREDOC_WORD.finditer(folded):
        body = heredoc_body(match[0]) or ""
        if match[1]:  # an unquoted delimiter: the shell runs the substitutions of the body
            for command in substitutions(re.sub(r"['\"#]", " ", body))[1]:
                check(command)
        if match[2]:  # perhaps no heredoc at all: the lines after it are commands
            check(body)
    text, inner = substitutions(folded)
    try:
        commands = segments(text, strict=True)
    except ValueError:
        if REWRITE_TEXT.search(cmd):
            block("the quotes of a command that names a history rewrite cannot be parsed")
        commands = segments(text)
    producer: list[str] = []
    for operator, toks in commands:
        for token in toks:
            for index in PLACEHOLDER.findall(token):
                check(inner[int(index)])
        toks = [restore(token, inner) for token in toks]
        rest = unwrap(toks)[1]
        piped, producer = (producer if PIPE.search(operator) else []), rest
        if not rest:
            continue
        head = basename(rest[0])
        script = nested_script(rest, piped)
        words = standard_input(rest)[0]
        if script is not None:
            check(script)
        elif head == "git":
            check_git(words[1:])
        elif head == "gh":
            check_gh(words[1:])
        elif head not in DATA_COMMANDS | SHELLS:
            fed = [heredoc_body(tok) or tok for tok in rest]
            if REWRITE_TEXT.search(" ".join(fed)):
                block(f"`{head}` runs text that names a history-rewriting command")


def main() -> None:
    try:
        data = json.load(sys.stdin)
    except json.JSONDecodeError:
        sys.exit(0)
    try:
        if data.get("tool_name") != "Bash":
            sys.exit(0)
        check((data.get("tool_input") or {}).get("command", ""))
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
