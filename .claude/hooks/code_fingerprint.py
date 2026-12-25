#!/usr/bin/env python3
"""Print one hash of the code in the current repository, for the Stop hook.

It covers every tracked and untracked file (path, executable bit and content; a deleted file
counts as a change), except those that only hold text or belong to a session: Markdown files,
`agent-logs/`, `.claude/tmp/` and `.claude/worktrees/`. Ignored files are left out, so an env
file is never read. Exits non-zero, printing nothing, when it cannot tell.
"""

from __future__ import annotations

import hashlib
import os
import subprocess

NOT_CODE = ("agent-logs/", ".claude/tmp/", ".claude/worktrees/")


def main() -> None:
    listed = subprocess.run(
        ["git", "ls-files", "-z", "--cached", "--others", "--exclude-standard"],
        capture_output=True, check=True,
    ).stdout  # fmt: skip
    digest = hashlib.sha256()
    for name in sorted({os.fsdecode(path) for path in listed.split(b"\0") if path}):
        if name.endswith(".md") or name.startswith(NOT_CODE):
            continue
        if os.path.islink(name):
            state = b"link " + os.fsencode(os.readlink(name))
        elif os.path.isfile(name):
            with open(name, "rb") as file:
                content = hashlib.sha256(file.read()).hexdigest()
            state = f"file {os.access(name, os.X_OK)} {content}".encode()
        else:
            state = b"absent"
        digest.update(os.fsencode(name) + b"\0" + state + b"\0")
    print(digest.hexdigest())


if __name__ == "__main__":
    main()
