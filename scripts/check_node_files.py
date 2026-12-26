#!/usr/bin/env python3
"""Node and TypeScript live in frontend/ only (ADR 0003); the rest of the repo is Python.

    python3 scripts/check_node_files.py

Fails on a package.json, a lockfile or a JavaScript/TypeScript source outside frontend/, and on
an installed node_modules anywhere, tracked or about to be. The plain browser scripts of the
HTMX pages (app/static/js/*.js, htmx included) are allowed: nothing builds them.
Standard library only.
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path, PurePosixPath

ROOT = Path(__file__).resolve().parents[1]
FRONTEND = "frontend"
PAGE_SCRIPTS = PurePosixPath("app/static/js")
NAMES = {
    "package.json", "package-lock.json", "npm-shrinkwrap.json", "yarn.lock", "pnpm-lock.yaml",
    "bun.lock", "bun.lockb",
}  # fmt: skip
SOURCES = {".ts", ".tsx", ".mts", ".cts", ".js", ".jsx", ".mjs", ".cjs"}


def misplaced(name: str) -> bool:
    path = PurePosixPath(name)
    if "node_modules" in path.parts:
        return True
    if path.parts[0] == FRONTEND or (path.parent == PAGE_SCRIPTS and path.suffix == ".js"):
        return False
    return path.name in NAMES or path.suffix.lower() in SOURCES


def main(root: Path = ROOT) -> int:
    listed = subprocess.run(
        ["git", "ls-files", "-z", "--cached", "--others", "--exclude-standard"],
        cwd=root, capture_output=True, text=True, check=True,
    ).stdout  # fmt: skip
    found = sorted(name for name in set(listed.split("\0")) - {""} if misplaced(name))
    for name in found:
        print(f"node files: {name} belongs in {FRONTEND}/ (or nowhere)", file=sys.stderr)
    return 1 if found else 0


if __name__ == "__main__":
    raise SystemExit(main())
