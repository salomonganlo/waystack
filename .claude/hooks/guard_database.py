#!/usr/bin/env python3
"""PreToolUse guard on Bash: agent work never touches the developer's database (D34).

Blocks an alembic (upgrade, downgrade, stamp, revision, merge), seed, migrate or app-run
command whose effective DATABASE_URL is unset or names `waystack-dev.db` (or the old
`waystack.db`). The URL is the inline `VAR=x` / `env VAR=x` of the command, else an
earlier `export` in the same command, else the session's environment. Read-only commands,
pytest (its tests use temporary files) and `make -n` pass.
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
MAKE_TARGETS = {"dev", "run", "seed", "setup", "migrate"}
DRY_RUN = {"-n", "--dry-run", "--just-print", "--recon"}
ASSIGNMENT = re.compile(r"^([A-Za-z_][A-Za-z0-9_]*)=(.*)$", re.DOTALL)


def block(reason: str) -> None:
    print(
        f"Blocked by guard_database: {reason}. Agent work uses the agent database: prefix the "
        f"command with {VAR}=sqlite:///<repo>/waystack-agent.db (waystack-dev.db is the "
        "developer's).",
        file=sys.stderr,
    )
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


def touches_database(toks: list[str]) -> str | None:
    """What the command is, when it writes a database; None for anything else."""
    if toks[:2] == ["uv", "run"]:
        toks = toks[2:]
        while toks and toks[0].startswith("-"):
            toks = toks[1:]
    if not toks:
        return None
    head = toks[0].rsplit("/", 1)[-1]
    rest = toks[1:]
    if head.startswith("python"):
        if rest[:1] == ["-m"] and len(rest) > 1:
            head, rest = rest[1], rest[2:]
        elif rest and rest[0].endswith(("seed_demo.py", "migrate.py")):
            return rest[0].rsplit("/", 1)[-1]
    words = [t for t in rest if not t.startswith("-")]
    if head == "alembic" and words and words[0] in ALEMBIC_WRITES:
        return f"alembic {words[0]}"
    if head == "fastapi" and words[:1] and words[0] in {"dev", "run"}:
        return f"fastapi {words[0]}"
    if head == "uvicorn":
        return "uvicorn"
    if head == "make" and not DRY_RUN & set(rest):
        hit = [t for t in words if t in MAKE_TARGETS]
        return f"make {hit[0]}" if hit else None
    return None


def main() -> None:
    try:
        data = json.load(sys.stdin)
    except json.JSONDecodeError:
        sys.exit(0)
    if data.get("tool_name") != "Bash":
        sys.exit(0)
    cmd = (data.get("tool_input") or {}).get("command", "")
    url = os.environ.get(VAR, "")
    for toks in segments(cmd):
        assigned, rest, exported = split_prefix(toks)
        if exported and not rest:
            url = assigned.get(VAR, url)
            continue
        what = touches_database(rest)
        if what is None:
            continue
        effective = assigned.get(VAR, url)
        if not effective:
            block(f"`{what}` with {VAR} unset would use the developer's database")
        if any(name in effective for name in FORBIDDEN):
            block(f"`{what}` is aimed at the developer's database")
    sys.exit(0)


if __name__ == "__main__":
    main()
