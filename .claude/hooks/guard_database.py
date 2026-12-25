#!/usr/bin/env python3
"""PreToolUse guard on Bash: agent work never touches the developer's database (D34).

Blocks an alembic (upgrade, downgrade, stamp, revision, merge), seed, migrate or app-run
command whose effective DATABASE_URL is unset or names `waystack-dev.db` (or the old
`waystack.db`). The URL is the inline `VAR=x` / `env VAR=x` of the command, else an
earlier `export` in the same command, else the session's environment; `uv run --env-file`
counts as unset unless the URL is inline, and `env -i` and `sudo` (without `-E`,
`--preserve-env`, or a `--preserve-env=LIST` naming it) drop the session's. Only real
command words are inspected: quoted text and heredoc bodies (commit messages, PR bodies)
are data, while these are read as commands: `bash -c "..."` (also `-lc`, `-ec`…), `eval`,
`$(...)` and backticks outside single quotes, `<(...)` and `>(...)` outside quotes, an
`echo`/`printf` piped into a shell, a heredoc or here-string fed to a shell (also
`bash -s args`, `sudo -s`, `sudo -i`) or to a `cat` piped into one, the string of
`env -S`, and the command behind a wrapper (`timeout`, `nohup`, `nice`, `time`,
`caffeinate`, `xargs`, `env`, `exec`, `command`, `sudo`) or a reserved word (`if`, `do`,
`{`, `!`…). Out of scope: a file or a download piped into a shell (`cat x.sh | bash`,
`curl … | sh`), since the hook cannot see what they send. Read-only commands, pytest (its
tests use temporary files), `command -v` and `make -n` (also bundled, `-nB`) pass. Input
the guard cannot read or a command it cannot parse (it crashes) is blocked.
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _shell import (
    PLACEHOLDER,
    basename,
    fold_heredocs,
    nested_script,
    positional,
    restore,
    segments,
    strip_uv_run,
    substitutions,
    unwrap,
)

VAR = "DATABASE_URL"
FORBIDDEN = ("waystack-dev.db", "waystack.db")
ALEMBIC_WRITES = {"upgrade", "downgrade", "stamp", "revision", "merge"}
ALEMBIC_VALUE_OPTIONS = {"-c", "--config", "-n", "--name", "-x"}
MAKE_TARGETS = {"dev", "run", "seed", "setup", "migrate"}
DRY_RUN = {"--dry-run", "--just-print", "--recon"}
MAKE_VALUE_FLAGS = set("CEfIjlOoW")  # in a bundle, the rest of the word is their value


def block(reason: str) -> None:
    print(
        f"Blocked by guard_database: {reason}. Agent work uses the agent database: prefix the "
        f"command with {VAR}=sqlite:///<checkout>/waystack-agent.db (waystack-dev.db is the "
        "developer's).",
        file=sys.stderr,
    )
    sys.exit(2)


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


def dry_run(make_args: list[str]) -> bool:
    """Whether make only prints: `-n` alone or bundled (`-nB`), or a long dry-run option."""
    for arg in make_args:
        if arg in DRY_RUN:
            return True
        if arg.startswith("-") and not arg.startswith("--"):
            for flag in arg[1:]:
                if flag == "n":
                    return True
                if flag in MAKE_VALUE_FLAGS:
                    break
    return False


def touches_database(toks: list[str]) -> tuple[str, bool] | None:
    """(what the command is, whether `uv run --env-file` was given) when it writes a database."""
    toks, env_file = strip_uv_run(toks)
    if not toks:
        return None
    head, rest = basename(toks[0]), toks[1:]
    if head.startswith("python"):
        target = python_target(rest)
        if target is None:
            return None
        name = basename(target[0]).rsplit(".", 1)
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
    if head == "make" and not dry_run(rest):
        hit = [word for word in positional(rest, set()) if word in MAKE_TARGETS]
        return (f"make {hit[0]}", env_file) if hit else None
    return None


def check(cmd: str, url: str) -> None:
    text, inner = substitutions(fold_heredocs(cmd))
    producer: list[str] = []
    for operator, toks in segments(text):
        for token in toks:
            for index in PLACEHOLDER.findall(token):
                check(inner[int(index)], url)
        toks = [restore(token, inner) for token in toks]
        prefix, rest = unwrap(toks, VAR)
        piped, producer = (producer if operator in {"|", "|&"} else []), rest
        if prefix.exported and not rest:
            url = prefix.assigned.get(VAR, url)
            continue
        if not rest:
            continue
        script = nested_script(rest, piped)
        if script is not None:
            check(script, prefix.value(VAR, url))
            continue
        found = touches_database(rest)
        if found is None:
            continue
        what, env_file = found
        effective = prefix.value(VAR, "" if env_file else url)
        if not effective:
            block(f"`{what}` with {VAR} unset would use the developer's database")
        if any(name in effective for name in FORBIDDEN):
            block(f"`{what}` is aimed at the developer's database")


def main() -> None:
    try:
        data = json.load(sys.stdin)
    except json.JSONDecodeError:
        sys.exit(0)
    try:
        if data.get("tool_name") != "Bash":
            sys.exit(0)
        check((data.get("tool_input") or {}).get("command", ""), os.environ.get(VAR, ""))
    except Exception as error:  # a guard that crashes must not let the command through
        print(
            f"Blocked by guard_database: it could not parse the command ({error!r}). Rerun it "
            f"with an explicit agent {VAR}, or report the command.",
            file=sys.stderr,
        )
        sys.exit(2)
    sys.exit(0)


if __name__ == "__main__":
    main()
