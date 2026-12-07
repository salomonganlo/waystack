#!/usr/bin/env python3
"""PreToolUse guard on Bash: agent work never touches the developer's database (D34).

Blocks an alembic (upgrade, downgrade, stamp, revision, merge), seed, migrate or app-run
command whose effective DATABASE_URL is unset or names `waystack-dev.db` (or the old
`waystack.db`). The URL is the inline `VAR=x` / `env VAR=x` of the command, else an
earlier `export` in the same command, else the session's environment; `uv run --env-file`
counts as unset unless the URL is inline. Only real command words are inspected: quoted
text and heredoc bodies (commit messages, PR bodies) are data, while `bash -c "..."` and
`eval` are read as commands. Read-only commands, pytest (its tests use temporary files)
and `make -n` pass.
"""

from __future__ import annotations

import json
import os
import re
import shlex
import sys

VAR = "DATABASE_URL"
FORBIDDEN = ("waystack-dev.db", "waystack.db")
ALEMBIC_WRITES = {"upgrade", "downgrade", "stamp", "revision", "merge"}
ALEMBIC_VALUE_OPTIONS = {"-c", "--config", "-n", "--name", "-x"}
UV_VALUE_OPTIONS = {
    "--env-file", "--with", "--with-editable", "--with-requirements", "--python", "-p",
    "--directory", "--project", "--group", "--extra", "--package", "--no-group",
}  # fmt: skip
MAKE_TARGETS = {"dev", "run", "seed", "setup", "migrate"}
DRY_RUN = {"-n", "--dry-run", "--just-print", "--recon"}
SHELLS = {"bash", "sh", "zsh", "dash"}
SEPARATORS = set(";&|\n()")
HEREDOC = re.compile(r"(?<!<)<<-?\s*(['\"]?)(\w+)\1")
ASSIGNMENT = re.compile(r"^([A-Za-z_][A-Za-z0-9_]*)=(.*)$", re.DOTALL)


def block(reason: str) -> None:
    print(
        f"Blocked by guard_database: {reason}. Agent work uses the agent database: prefix the "
        f"command with {VAR}=sqlite:///<checkout>/waystack-agent.db (waystack-dev.db is the "
        "developer's).",
        file=sys.stderr,
    )
    sys.exit(2)


def strip_heredocs(cmd: str) -> str:
    """The command without the bodies of its heredocs (their delimiter lines go too)."""
    kept: list[str] = []
    delimiter: str | None = None
    for line in cmd.split("\n"):
        if delimiter is not None:
            if line.strip() == delimiter:
                delimiter = None
            continue
        kept.append(line)
        match = HEREDOC.search(line)
        if match:
            delimiter = match.group(2)
    return "\n".join(kept)


def segments(cmd: str) -> list[list[str]]:
    """The simple commands of `cmd`; operators outside quotes separate them."""
    text = strip_heredocs(cmd)
    lexer = shlex.shlex(text, posix=True, punctuation_chars=";&|\n()<>")
    lexer.whitespace = " \t\r"
    lexer.whitespace_split = True
    try:
        tokens = list(lexer)
    except ValueError:
        tokens = text.split()
    out: list[list[str]] = [[]]
    for token in tokens:
        if set(token) <= SEPARATORS:
            out.append([])
        else:
            out[-1].append(token)
    return [toks for toks in out if toks]


def split_prefix(toks: list[str]) -> tuple[dict[str, str], list[str], bool]:
    """Leading assignments, `export` and `env` words off; returns (assignments, rest, exported)."""
    assigned: dict[str, str] = {}
    exported = bool(toks) and toks[0] == "export"
    while toks:
        match = ASSIGNMENT.match(toks[0])
        if match:
            assigned[match.group(1)] = match.group(2)
        elif toks[0] not in {"export", "env"}:
            break
        toks = toks[1:]
    return assigned, toks, exported


def positional(args: list[str], value_options: set[str]) -> list[str]:
    """`args` without options and the values the options take."""
    words: list[str] = []
    skip = False
    for arg in args:
        if skip:
            skip = False
        elif arg in value_options:
            skip = True
        elif not arg.startswith("-"):
            words.append(arg)
    return words


def strip_uv_run(toks: list[str]) -> tuple[list[str], bool]:
    """`uv run [options]` off; returns (the command, whether `--env-file` was given)."""
    if toks[:2] != ["uv", "run"]:
        return toks, False
    rest, env_file, i = toks[2:], False, 0
    while i < len(rest) and rest[i].startswith("-"):
        option = rest[i]
        env_file = env_file or option == "--env-file" or option.startswith("--env-file=")
        i += 2 if option in UV_VALUE_OPTIONS else 1
    return rest[i:], env_file


def python_target(args: list[str]) -> tuple[str, list[str], bool] | None:
    """(module or script, the arguments after it, whether it is a module) of a python call."""
    i = 0
    while i < len(args) and args[i].startswith("-"):
        if args[i] == "-c":
            return None
        if args[i] == "-m" and i + 1 < len(args):
            return args[i + 1], args[i + 2 :], True
        i += 1
    return (args[i], args[i + 1 :], False) if i < len(args) else None


def touches_database(toks: list[str]) -> tuple[str, bool] | None:
    """(what the command is, whether `uv run --env-file` was given) when it writes a database."""
    toks, env_file = strip_uv_run(toks)
    if not toks:
        return None
    head, rest = toks[0].rsplit("/", 1)[-1], toks[1:]
    if head.startswith("python"):
        target = python_target(rest)
        if target is None:
            return None
        name = target[0].rsplit("/", 1)[-1].rsplit(".", 1)
        stem = name[-1] if target[2] else name[0]
        if stem in {"seed_demo", "migrate"}:
            return stem, env_file
        head, rest = stem, target[1]
    if head == "alembic":
        words = positional(rest, ALEMBIC_VALUE_OPTIONS)
        return (f"alembic {words[0]}", env_file) if words and words[0] in ALEMBIC_WRITES else None
    if head == "fastapi":
        words = positional(rest, set())
        return (f"fastapi {words[0]}", env_file) if words and words[0] in {"dev", "run"} else None
    if head == "uvicorn":
        return "uvicorn", env_file
    if head == "make" and not DRY_RUN & set(rest):
        hit = [word for word in positional(rest, set()) if word in MAKE_TARGETS]
        return (f"make {hit[0]}", env_file) if hit else None
    return None


def check(cmd: str, url: str) -> None:
    for toks in segments(cmd):
        assigned, rest, exported = split_prefix(toks)
        if exported and not rest:
            url = assigned.get(VAR, url)
            continue
        if not rest:
            continue
        head = rest[0].rsplit("/", 1)[-1]
        if head in SHELLS and "-c" in rest[1:-1]:
            check(rest[rest.index("-c") + 1], assigned.get(VAR, url))
            continue
        if head == "eval":
            check(" ".join(rest[1:]), assigned.get(VAR, url))
            continue
        found = touches_database(rest)
        if found is None:
            continue
        what, env_file = found
        effective = assigned.get(VAR, "" if env_file else url)
        if not effective:
            block(f"`{what}` with {VAR} unset would use the developer's database")
        if any(name in effective for name in FORBIDDEN):
            block(f"`{what}` is aimed at the developer's database")


def main() -> None:
    try:
        data = json.load(sys.stdin)
    except json.JSONDecodeError:
        sys.exit(0)
    if data.get("tool_name") != "Bash":
        sys.exit(0)
    check((data.get("tool_input") or {}).get("command", ""), os.environ.get(VAR, ""))
    sys.exit(0)


if __name__ == "__main__":
    main()
