#!/usr/bin/env python3
"""PreToolUse guard on Bash: never rewrite git history.

Worklog rule: "Don't squash, rebase or force-push your history, because that
removes the link between this log and your code."
Backstop for the deny list in .claude/settings.json, which simple prefix
matching can miss (git -C dir rebase, chained commands, flags in other orders).
"""

from __future__ import annotations

import json
import re
import shlex
import sys

GIT_GLOBAL_OPTS_WITH_ARG = {"-C", "-c", "--git-dir", "--work-tree", "--namespace"}


def block(reason: str) -> None:
    print(f"Blocked by guard_git: {reason}. History must stay as it is (no squash, rebase, "
          "amend or force-push). Make a new commit instead; for a wrong commit use `git revert`.",
          file=sys.stderr)
    sys.exit(2)


def segments(cmd: str) -> list[list[str]]:
    out: list[list[str]] = []
    for part in re.split(r"&&|\|\||[;|&\n]", cmd):
        try:
            toks = shlex.split(part)
        except ValueError:
            toks = part.split()
        if toks:
            out.append(toks)
    return out


def check_git(args: list[str]) -> None:
    i = 0
    while i < len(args) and args[i].startswith("-"):
        i += 2 if args[i] in GIT_GLOBAL_OPTS_WITH_ARG else 1
    if i >= len(args):
        return
    sub, rest = args[i], args[i + 1:]
    flags = set(rest)
    if sub in {"rebase", "filter-branch", "filter-repo", "replace"}:
        block(f"`git {sub}` rewrites history")
    if sub == "pull" and any(f in {"--rebase", "-r", "--rebase=true", "--rebase=merges", "--rebase=interactive"} for f in rest):
        block("`git pull --rebase` rewrites local commits")
    if sub == "commit" and flags & {"--amend", "--fixup", "--squash"} | {f for f in rest if f.startswith(("--fixup=", "--squash="))}:
        block("amending or fixup commits rewrite history")
    if sub == "reset" and "--hard" in flags:
        block("`git reset --hard` can drop commits")
    if sub == "merge" and "--squash" in flags:
        block("squash merges lose the commit trail")
    if sub == "push":
        if flags & {"--force", "-f", "--force-with-lease", "--force-if-includes", "--mirror", "--delete", "-d"} or \
           any(f.startswith("--force-with-lease=") for f in rest) or \
           any(f.startswith("+") for f in rest):
            block("force or destructive push")
    if sub == "config" and any("rebase" in f.lower() or "autosquash" in f.lower() for f in rest):
        block("changing rebase settings")
    if sub == "flow" and (flags & {"-S", "--squash", "-r", "--rebase"} or "rebase" in rest):
        block("git-flow squash or rebase")


def check_gh(args: list[str]) -> None:
    if args[:2] == ["pr", "merge"] and set(args) & {"--squash", "-s", "--rebase", "-r"}:
        block("squash or rebase merge on GitHub")


def main() -> None:
    try:
        data = json.load(sys.stdin)
    except json.JSONDecodeError:
        sys.exit(0)
    if data.get("tool_name") != "Bash":
        sys.exit(0)
    cmd = (data.get("tool_input") or {}).get("command", "")
    # Coarse net for nested shells: bash -c "git rebase ...", eval, xargs.
    if re.search(r"\bgit\s+(?:-C\s+\S+\s+)?(?:rebase|filter-branch|filter-repo)\b", cmd):
        block("history-rewriting git command")
    if re.search(r"\bgit\s+push\b[^;&|]*(?:--force|\s-f\b|\s\+\S)", cmd):
        block("force push")
    for toks in segments(cmd):
        while toks and re.match(r"^[A-Z_][A-Z0-9_]*=", toks[0]):  # VAR=x git ...
            toks = toks[1:]
        if not toks:
            continue
        head = toks[0].rsplit("/", 1)[-1]
        if head == "git":
            check_git(toks[1:])
        elif head == "gh":
            check_gh(toks[1:])
    sys.exit(0)


if __name__ == "__main__":
    main()
