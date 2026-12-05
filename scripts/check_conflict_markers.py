#!/usr/bin/env python3
"""Reject staged files that still hold git conflict markers (run by .githooks/pre-commit).

A start (`<<<<<<< `), base (`||||||| `) or end (`>>>>>>> `) marker is always a
leftover. A bare `=======` line is one only in a file that also holds a start or
end marker: alone, it is a Markdown heading underline.

Standard library only, so it runs before the app's environment exists.
"""

from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
EDGE = re.compile(r"^(<{7}|\|{7}|>{7})(?: |$)")
MIDDLE = re.compile(r"^={7}$")
GITLINK = "160000"


def marker_lines(text: str) -> list[int]:
    """1-based numbers of the lines that are conflict markers."""
    lines = text.splitlines()
    edges = [n for n, line in enumerate(lines, 1) if EDGE.match(line)]
    if not edges:
        return []
    middles = [n for n, line in enumerate(lines, 1) if MIDDLE.match(line)]
    return sorted(edges + middles)


def git(root: Path, *args: str) -> bytes:
    return subprocess.run(["git", *args], cwd=root, capture_output=True, check=True).stdout


def staged_files(root: Path) -> list[str]:
    """Added or changed paths in the index, without submodules (gitlinks hold no text)."""
    raw = git(root, "diff", "--cached", "--raw", "--no-renames", "--diff-filter=ACM", "-z").decode()
    fields = raw.split("\0")
    # Each entry is ":old_mode new_mode old_sha new_sha status" then the path.
    return [
        path
        for meta, path in zip(fields[0::2], fields[1::2])
        if meta and meta.split()[1] != GITLINK
    ]


def main(root: Path = ROOT) -> int:
    problems: list[str] = []
    for name in staged_files(root):
        blob = git(root, "show", f":{name}")
        if b"\0" in blob:  # binary
            continue
        lines = marker_lines(blob.decode("utf-8", errors="replace"))
        problems += [f"{name}:{n}" for n in lines]
    if not problems:
        return 0
    print("pre-commit: conflict markers in staged files:", file=sys.stderr)
    for problem in problems[:20]:
        print(f"  {problem}", file=sys.stderr)
    print("Finish resolving the merge, then stage the files again.", file=sys.stderr)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
