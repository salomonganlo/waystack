#!/usr/bin/env python3
"""PreToolUse guard: the project's historical records stay as they are (ADR 0001).

The worklog holds decisions D1 to D44, and docs/CHALLENGE.md and STACK_TIERS.md are the brief
of the hackathon that Waystack began with. New decisions go in docs/adr/.
"""

from __future__ import annotations

import json
import os
import re
import sys
from pathlib import Path

PROJECT = Path(os.environ.get("CLAUDE_PROJECT_DIR") or Path(__file__).resolve().parents[2])
READONLY = {"STACK_TIERS.md", "docs/CHALLENGE.md", ".worklog/README.md"}
RECORD = r"(STACK_TIERS\.md|docs/CHALLENGE\.md|\.worklog/README\.md)"
BASH_WRITE = re.compile(
    r"(>{1,2}\s*|\b(sed\s+-i\S*|perl\s+-p?i\S*|tee|mv|rm|cp|truncate|git\s+rm|git\s+mv)\b[^;&|]*?)"
    + RECORD
)


def block(what: str) -> None:
    print(f"Blocked by guard_readonly: {what} is a read-only historical record. "
          "Write new decisions in docs/adr/ instead.", file=sys.stderr)
    sys.exit(2)


def main() -> None:
    try:
        data = json.load(sys.stdin)
    except json.JSONDecodeError:
        sys.exit(0)
    ti = data.get("tool_input") or {}
    if data.get("tool_name") == "Bash":
        cmd = ti.get("command", "")
        m = BASH_WRITE.search(cmd)
        if m and not re.search(rf"\bcp\s+{RECORD}\s", cmd):  # copying *from* is fine
            block(m.group(3))
        sys.exit(0)
    path = ti.get("file_path") or ""
    try:
        rel = str(Path(path).resolve().relative_to(PROJECT.resolve()))
    except ValueError:
        sys.exit(0)
    if rel in READONLY:
        block(rel)
    sys.exit(0)


if __name__ == "__main__":
    main()
