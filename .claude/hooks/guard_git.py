#!/usr/bin/env python3
"""PreToolUse guard on Bash: git history stays as it is.

Blocked, on every branch and whether or not the commits are pushed: `rebase`, `commit --amend`,
`commit --fixup`/`--squash`, `commit --no-verify`, `reset --hard`, `filter-branch`, `filter-repo`, `replace`,
`pull --rebase`, `merge --squash`, rebase settings, force and mirror pushes, pushes that delete
a branch or a tag or skip the pre-push hook, another `core.hooksPath` than `.githooks`, and on
GitHub: squash and rebase merges, merges and closed pull requests that delete the branch, the
setting that deletes merged branches, `gh release delete --cleanup-tag`, `gh repo delete`, and the `gh api` calls
that do the same (REST, or a GraphQL query on the command line).

Only real command words count (see `_shell.py`): commit messages, quoted text and heredoc bodies
are data. A command the parser cannot follow (`python -c`, `find -exec`) is searched as text.
Out of scope: git aliases already in the config, script files, and a `gh api` body read from a
file (`--input body.json`) or an endpoint in a variable.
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
    printed,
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
GH_OPTION = r"(?:\s+-(?:R\s+|-repo\s+)?\S+)*"
REWRITE_TEXT = re.compile(
    rf"\bgit{GIT_OPTION}\s+(?:rebase|filter-branch|filter-repo)\b"
    rf"|\bgit{GIT_OPTION}\s+commit\b[^;&|\n]*\s--(?:amend|no-veri\w*)\b"
    rf"|\bgit{GIT_OPTION}\s+reset\b[^;&|\n]*\s--hard\b"
    rf"|\bgit{GIT_OPTION}\s+push\b[^;&|\n]*(?:--force|--mirror|--delete|--no-veri|\s-[fd]\b|\s\+\S)"
    rf"|\bgh{GH_OPTION}\s+pr{GH_OPTION}\s+merge\b[^;&|\n]*"
    r"\s(?:--(?:squash|rebase|delete-branch)|-[A-Za-z]*[srd])\b"
    rf"|\bgh{GH_OPTION}\s+pr{GH_OPTION}\s+close\b[^;&|\n]*\s(?:--delete-branch|-[A-Za-z]*d)\b"
    rf"|\bgit{GIT_OPTION}\s+config\b[^;&|\n]*(?:unset\b[^;&|\n]*\b(?i:core\.hookspath)"
    r"|\b(?i:core\.hookspath)\s+(?!\.githooks\b)[^\s'\";&|)])"
    rf"|\bgh{GH_OPTION}\s+repo{GH_OPTION}\s+delete\b"
    r"|\bgh\s+release\b[^;&|\n]*\s--cleanup-tag\b"
    r"|\bgh\s+api\b(?=[^;&|\n]*\bDELETE\b)[^;&|\n]*/git/refs\b"
    r"|\bgh\s+api\b[^;&|\n]*\bmerge_method=(?:squash|rebase)\b"
)
GIT_VALUE_OPTIONS = {"-C", "-c", "--git-dir", "--work-tree", "--namespace", "--config-env"}
GH_API_VALUE_OPTIONS = {
    "-X", "--method", "-f", "--raw-field", "-F", "--field", "-H", "--header", "-q", "--jq",
    "-t", "--template", "-p", "--preview", "--cache", "--hostname", "--input", "-R", "--repo",
}  # fmt: skip
GH_API_FIELD = re.compile(r"(?:-[A-Za-z]*[fF]=?|--(?:raw-)?field=)?(\w+)=(.*)", re.DOTALL)
GH_API_METHOD = re.compile(r"(?i)(?:-[a-z]*X=?|--method=)([a-z]+)")
# In the body or the address of a merge request, and in a GraphQL query.
SQUASH_BODY = re.compile(r"""["']merge_method["']\s*:\s*["'](?:squash|rebase)["']""")
SQUASH_QUERY = re.compile(r"[?&]merge_method=(?:squash|rebase)\b")
GRAPHQL_REWRITE = re.compile(r"\b(?:deleteRef|mergeMethod\s*:\s*(?:SQUASH|REBASE))\b")
WHOLE_REPOSITORY = re.compile(r"(?:https?://[^/]+)?/?repos/[^/]+/[^/]+/?")
HOOKS_PATH = "core.hookspath"
COMMIT_VALUE_OPTIONS = {
    "--message", "--file", "--reuse-message", "--reedit-message", "--template", "--author",
    "--date", "--trailer", "--cleanup", "--pathspec-from-file",
}  # fmt: skip
FALSE = {"0", "f", "F", "false", "FALSE", "False"}  # as gh reads a flag's value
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
        if long_option(arg, "--no-verify", 8):
            block("the push would skip the pre-push checks")
    if any(len(ref) > 1 and ref[0] == ":" for ref in positional(args, PUSH_VALUE_OPTIONS)):
        block("the push would delete a branch or a tag")


def skips_hooks(args: list[str]) -> bool:
    """Whether `git commit` gets `--no-verify` or `-n`, alone or bundled (`-anm x`)."""
    value = False
    for arg in args:
        if value:
            value = False
        elif arg == "--":
            return False
        elif long_option(arg, "--no-verify", 8):
            return True
        elif arg in COMMIT_VALUE_OPTIONS:
            value = True
        elif re.match(r"-[A-Za-z]", arg):
            flags = re.split(r"[mFCctuS]", arg[1:], maxsplit=1)  # the rest is a value
            if "n" in flags[0]:
                return True
            value = flags[1:] == [""] and arg[-1] not in "uS"  # those two only take a glued one
    return False


def check_hooks_path(args: list[str]) -> None:
    """Check the arguments of a `git config` that names core.hooksPath: only reading it, and the
    documented setup, leave the checks on."""
    words = [arg.lower() for arg in args]
    if any(long_option(arg, "--remove-section", 5) for arg in args) or "remove-section" in words:
        if "core" in words:
            block("it would remove the setting that runs the git hooks")
    if HOOKS_PATH not in words:
        return
    at = words.index(HOOKS_PATH)
    if any(word.startswith("--uns") for word in words) or "unset" in words[:at]:
        block("it would turn the git hooks off")
    if "get" in words[:at] or any(word.startswith("--get") for word in words):
        return
    if any(value != ".githooks" for value in positional(args[at + 1 :], set())):
        block("the git hooks live in .githooks")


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
    if sub == "commit" and skips_hooks(rest):
        block("the commit would skip the pre-commit checks")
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
    if any(name == "--config-env" and value.lower().startswith(HOOKS_PATH) for name, value in options):
        block("the command would skip the git hooks")
    if any(
        name == "-c"
        and value.lower().startswith(HOOKS_PATH)
        and value.partition("=")[2] != ".githooks"
        for name, value in options
    ):
        block("the command would skip the git hooks")
    if sub == "config":
        check_hooks_path(rest)
    if sub == "push":
        check_push(rest)
    if sub == "config" and any(re.search(r"(?i)rebase|autosquash", arg) for arg in rest):
        block("it changes rebase settings")
    if sub == "flow" and ({"-S", "--squash", "-r", "--rebase"} & set(rest) or "rebase" in rest):
        block("git-flow squash or rebase")
    if sub in {"submodule", "bisect"} and REWRITE_TEXT.search(" ".join(rest)):
        block(f"`git {sub}` runs a history-rewriting command")


def check_gh(args: list[str], body: str) -> None:
    """Check a gh command; `body` is what it can read on its standard input."""
    words = positional(args, {"-R", "--repo"})
    flags = [arg.partition("=")[0] if arg.startswith("-") else arg for arg in args]
    if words[:2] == ["pr", "merge"]:
        if any(
            long_option(arg, "--squash", 3)
            or long_option(arg, "--rebase", 4)
            or short_flag(arg, "s")
            or short_flag(arg, "r")
            for arg in flags
        ):
            block("squash or rebase merge on GitHub")
        if any(long_option(arg, "--delete-branch", 4) or short_flag(arg, "d") for arg in flags):
            block("the merge would delete the branch on GitHub")
    if words[:2] == ["pr", "close"]:
        if any(long_option(arg, "--delete-branch", 4) or short_flag(arg, "d") for arg in flags):
            block("it would delete the branch on GitHub")
    if words[:2] == ["repo", "edit"] and any(
        arg.partition("=")[0] == "--delete-branch-on-merge" and arg.partition("=")[2] not in FALSE
        for arg in args
    ):
        block("GitHub would delete each merged branch")
    if words[:2] == ["release", "delete"] and "--cleanup-tag" in flags:
        block("it would delete the release's tag")
    if words[:2] == ["repo", "delete"]:
        block("it would delete the repository")
    if words[:1] == ["api"]:
        check_gh_api(args, body)


def check_gh_api(args: list[str], body: str) -> None:
    fields = dict(match.groups() for match in map(GH_API_FIELD.fullmatch, args) if match)
    # The address of the call, and the method after a bundle such as `-iX DELETE`.
    words = positional(args, GH_API_VALUE_OPTIONS)[1:]
    refs, method = any("/git/refs" in word for word in words), ""
    for arg, after in zip(args, [*args[1:], ""]):
        if arg == "--method" or re.fullmatch(r"-[A-Za-z]*X", arg):
            method = after.upper()
        elif match := GH_API_METHOD.fullmatch(arg):
            method = match[1].upper()
    if method == "DELETE" and refs:
        block("it would delete a branch or a tag on GitHub")
    if method == "DELETE" and any(map(WHOLE_REPOSITORY.fullmatch, words)):
        block("it would delete the repository")
    if refs and fields.get("force", "").lower() == "true":
        block("it would force-push a branch or a tag on GitHub")
    if fields.get("delete_branch_on_merge", "").lower() == "true":
        block("GitHub would delete each merged branch")
    if (
        fields.get("merge_method", "").lower() in {"squash", "rebase"}
        or any(map(SQUASH_QUERY.search, words))
        or SQUASH_BODY.search(body)
    ):
        block("squash or rebase merge on GitHub")
    if "graphql" in words and GRAPHQL_REWRITE.search(f"{fields.get('query', '')} {body}"):
        block("the query deletes a branch or a tag, or squashes or rebases a merge")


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
        prefix, rest = unwrap(toks)
        if any(
            name.startswith("GIT_CONFIG_") and HOOKS_PATH in value.lower()
            for name, value in prefix.assigned.items()
        ):
            block("the variable would turn the git hooks off")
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
            check_gh(words[1:], standard_input(rest)[1] or printed(piped) or "")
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
