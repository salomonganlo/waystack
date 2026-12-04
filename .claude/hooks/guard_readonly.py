#!/usr/bin/env python3
"""PreToolUse guard: the challenge inputs stay exactly as provided.

skills.json is the skill graph that gap analysis must start from; custom skills
go in the app's database, never into this file. STACK_TIERS.md and the brief in
docs/CHALLENGE.md are reference material.
"""

from __future__ import annotations

import json
import os
import re
import sys
from pathlib import Path

PROJECT = Path(os.environ.get("CLAUDE_PROJECT_DIR") or Path(__file__).resolve().parents[2])
READONLY = {"skills.json", "STACK_TIERS.md", "docs/CHALLENGE.md"}
BASH_WRITE = re.compile(
    r"(>{1,2}\s*|\b(sed\s+-i\S*|perl\s+-p?i\S*|tee|mv|rm|cp|truncate|git\s+rm|git\s+mv)\b[^;&|]*?)"
    r"(skills\.json|STACK_TIERS\.md|docs/CHALLENGE\.md)"
)


def block(what: str) -> None:
    print(f"Blocked by guard_readonly: {what} is a read-only challenge input. "
          "Store custom skills in the app database (custom_skills table) instead.", file=sys.stderr)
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
        if m and not re.search(r"\bcp\s+(skills\.json|STACK_TIERS\.md)\s", cmd):  # copying *from* is fine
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
