#!/usr/bin/env python3
"""pre-commit: block secrets and personal data before they become permanent.

A leak that reaches a commit can't be removed without rewriting history, which
the rules forbid, so this runs on the staged content of every file.
"""

from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
from _leaks import find_leaks  # noqa: E402

BINARY = {".png", ".jpg", ".jpeg", ".gif", ".ico", ".pdf", ".db", ".sqlite", ".mp4"}
ENV_FILE = re.compile(r"(^|/)\.env(\.[A-Za-z0-9_-]+)?$")
ENV_TEMPLATE = re.compile(r"(^|/)\.env\.(example|sample|template)$")


def git(root: Path, *args: str) -> str:
    return subprocess.run(
        ["git", *args], cwd=root, capture_output=True, text=True, check=False
    ).stdout


def main(root: Path = ROOT) -> int:
    problems: list[str] = []
    for rel in git(root, "diff", "--cached", "--name-only", "--diff-filter=ACMR").splitlines():
        if ENV_FILE.search(rel) and not ENV_TEMPLATE.search(rel):
            problems.append(f"{rel}: env files are never committed")
            continue
        if Path(rel).suffix.lower() in BINARY or rel.startswith("tests/fixtures/"):
            continue
        text = git(root, "show", f":{rel}")
        personal = rel.startswith(("agent-logs/", ".worklog/")) or rel.endswith(".md")
        problems += [f"{rel}: {leak}" for leak in find_leaks(text, personal=personal)]
        if not personal and (leaks := find_leaks(text)) and any("personal" in x for x in leaks):
            problems.append(f"{rel}: home path or username in source")
        if rel.startswith("agent-logs/") and re.search(
            r'"(accountUuid|organizationUuid|sessionId)"', text
        ):
            problems.append(f"{rel}: account/session id field")
    for p in sorted(set(problems)):
        print(f"pre-commit LEAK {p}", file=sys.stderr)
    if problems:
        print(
            "Fix the file (logs: re-run `python3 .claude/hooks/export_session_log.py --all --force`), "
            "then stage again.",
            file=sys.stderr,
        )
    return 1 if problems else 0


if __name__ == "__main__":
    raise SystemExit(main())
