#!/usr/bin/env python3
"""The skill graph may change, but an ID keeps its skill: saved profiles, gaps and paths hold IDs.

    python3 scripts/check_skill_ids.py [--base REV]   # default: origin/develop

Compares skills.json on disk with the one at the merge base of HEAD and REV. Fails when an ID
disappeared, now names another skill (case and spacing aside), or is listed twice. New IDs and
new parents are fine. When it cannot read the base, it fails too.
Standard library only.
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
FILE = "skills.json"


def git(root: Path, *args: str) -> str:
    return subprocess.run(
        ["git", *args], cwd=root, capture_output=True, text=True, encoding="utf-8", check=True
    ).stdout


def problems(base: list[dict], current: list[dict]) -> list[str]:
    """What changed in `current` that would give saved data another meaning."""
    found: list[str] = []
    names: dict[int, str] = {}
    for skill in current:
        if skill["id"] in names:
            found.append(f"ID {skill['id']} is listed twice")
        names[skill["id"]] = skill["name"]
    for skill in base:
        name = names.get(skill["id"])
        if name is None:
            found.append(f"ID {skill['id']} ({skill['name']}) disappeared")
        elif name.casefold().split() != skill["name"].casefold().split():
            found.append(f"ID {skill['id']} was {skill['name']}, now {name}")
    return found


def main(argv: list[str], root: Path = ROOT) -> int:
    parser = argparse.ArgumentParser(description="Check that skill IDs keep their skill.")
    parser.add_argument("--base", default="origin/develop", help="the branch or commit to compare")
    base = parser.parse_args(argv).base
    try:
        start = git(root, "merge-base", "HEAD", base).strip()
        before = json.loads(git(root, "show", f"{start}:{FILE}"))
        found = problems(before, json.loads((root / FILE).read_text(encoding="utf-8")))
    except (subprocess.CalledProcessError, OSError, ValueError, KeyError, TypeError) as error:
        print(f"skill IDs: cannot compare {FILE} with {base}: {error!r}", file=sys.stderr)
        return 1
    for problem in found:
        print(f"skill IDs: {problem}", file=sys.stderr)
    if found:
        print("Give a new skill a new ID, and migrate saved data before removing one.",
              file=sys.stderr)  # fmt: skip
    return 1 if found else 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
