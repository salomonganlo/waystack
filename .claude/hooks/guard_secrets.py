#!/usr/bin/env python3
"""PreToolUse guard: no secrets in the repo, the logs or the chat.

README rule: "Never keep a secret. No keys, tokens or .env values in your
repo, your logs or the data your service stores."
Exit 2 blocks the tool call and shows the reason to Claude.
"""

from __future__ import annotations

import json
import os
import re
import sys
from pathlib import Path

PROJECT = Path(
    os.environ.get("CLAUDE_PROJECT_DIR") or Path(__file__).resolve().parents[2]
)
sys.path.insert(0, str(PROJECT / "scripts"))
from _leaks import SECRET_PATTERNS

ENV_FILE = re.compile(r"(^|/)\.env(\.[A-Za-z0-9_-]+)?$")
ENV_TEMPLATE = re.compile(r"(^|/)\.env\.(example|sample|template)$")
FIXTURE_DIRS = ("tests/fixtures/",)

# Shell commands that would print secret values into the transcript.
LEAKY_BASH = [
    # Same line only ([^...\n]), so heredoc bodies that mention .env (e.g. .gitignore) pass.
    (
        re.compile(
            r"\b(cat|less|more|head|tail|bat|nl|strings|xxd|od|grep|rg|awk|sed|cp|source)\b"
            r"[^|;&\n<]*\.env(?:\.(?!(?:example|sample|template)\b)[\w-]+)?(?![\w.-])",
            re.MULTILINE,
        ),
        "reads a .env file",
    ),
    (
        re.compile(r"(^|[;&|]\s*)\.\s+[^|;&\n]*\.env(?:\.(?!(?:example|sample|template)\b)[\w-]+)?(?![\w.-])", re.MULTILINE),
        "sources a .env file",
    ),
    (
        re.compile(r"(^|[;&|(]\s*)(printenv|env|set|export\s+-p)\s*($|[|;&>)])"),
        "dumps the environment",
    ),
    (
        re.compile(r"\$\{?[A-Za-z_]*(API_KEY|TOKEN|SECRET|PASSWORD)\b"),
        "expands a secret variable",
    ),
]


def block(reason: str) -> None:
    print(
        f"Blocked by guard_secrets: {reason}. Secrets live only in .env (gitignored) "
        "and are read by the app through pydantic-settings; use .env.example for names.",
        file=sys.stderr,
    )
    sys.exit(2)


def rel(path: str) -> str:
    try:
        return str(Path(path).resolve().relative_to(PROJECT.resolve()))
    except ValueError:
        return path


def main() -> None:
    try:
        data = json.load(sys.stdin)
    except json.JSONDecodeError:
        sys.exit(0)
    tool = data.get("tool_name", "")
    ti = data.get("tool_input") or {}

    if tool == "Bash":
        cmd = ti.get("command", "")
        for pat, what in LEAKY_BASH:
            if pat.search(cmd):
                block(f"this command {what}")
        for name, pat in SECRET_PATTERNS.items():
            if pat.search(cmd):
                block(f"the command contains a {name}")
        sys.exit(0)

    path = rel(ti.get("file_path") or ti.get("notebook_path") or "")
    if path and ENV_FILE.search(path) and not ENV_TEMPLATE.search(path):
        block(
            f"writing {path} — the agent never writes real env files; ask the user to fill it"
        )

    content = "\n".join(
        str(x)
        for x in (
            ti.get("content"),
            ti.get("new_string"),
            ti.get("new_source"),
            *[
                e.get("new_string")
                for e in ti.get("edits") or []
                if isinstance(e, dict)
            ],
        )
        if x
    )
    if path.startswith(FIXTURE_DIRS):
        sys.exit(0)
    for name, pat in SECRET_PATTERNS.items():
        if pat.search(content):
            block(f"the new content of {path or 'the file'} contains a {name}")
    sys.exit(0)


if __name__ == "__main__":
    main()
