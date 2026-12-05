#!/usr/bin/env python3
"""Fill each decision's **Commits:** field in .worklog/README.md from the current branch's history
(plus the commits being merged in while a merge is in progress).

A commit can't contain its own hash, so every commit records the hashes of the
earlier commits tagged `Decision: Dn`. The pre-commit hook runs this, so the
worklog never falls behind (and amending is never needed).

    python3 scripts/sync_decision_commits.py           # rewrite the field where it differs
    python3 scripts/sync_decision_commits.py --check   # exit 1 if any field is out of date
"""

from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
WORKLOG = ROOT / ".worklog" / "README.md"
PENDING = "filled in the next commit"
# A heading may name several IDs ("### D10 + D12. Title"); the entry then lists all their commits.
ENTRY = re.compile(r"(?ms)^###\s+(D\d+(?:\s*\+\s*D\d+)*)\..*?(?=^###\s|^##\s|\Z)")
FIELD = re.compile(r"(?m)^(- \*\*Commits:\*\*)[^\n]*$")


def git(*args: str) -> str:
    return subprocess.run(
        ["git", *args], cwd=ROOT, capture_output=True, text=True, check=False
    ).stdout


def merge_heads() -> list[str]:
    """The commits being merged in, if a merge is in progress (one per line, octopus too)."""
    path = Path(git("rev-parse", "--git-path", "MERGE_HEAD").strip())
    path = path if path.is_absolute() else ROOT / path
    return path.read_text(encoding="utf-8").split() if path.is_file() else []


def hashes_for(*numbers: int) -> list[str]:
    revs = ["HEAD", *merge_heads()]
    greps = [f"--grep=^Decision: D{n}$" for n in numbers]
    out = git("log", *revs, "--reverse", "--format=%h", "--abbrev=7", *greps)
    return out.split()


def synced(text: str) -> str:
    def fix_entry(m: re.Match[str]) -> str:
        hashes = hashes_for(*map(int, re.findall(r"\d+", m.group(1))))
        value = ", ".join(f"`{h}`" for h in hashes) if hashes else PENDING
        return FIELD.sub(lambda f: f"{f.group(1)} {value}", m.group(0), count=1)

    return ENTRY.sub(fix_entry, text)


def main(argv: list[str]) -> int:
    if not WORKLOG.exists():
        return 0
    text = WORKLOG.read_text(encoding="utf-8")
    new = synced(text)
    if new == text:
        return 0
    if "--check" in argv:
        print(
            "worklog: some decisions' Commits fields are out of date "
            "(run python3 scripts/sync_decision_commits.py)",
            file=sys.stderr,
        )
        return 1
    WORKLOG.write_text(new, encoding="utf-8")
    print("worklog: Commits fields updated from git history")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
