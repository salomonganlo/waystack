#!/usr/bin/env python3
"""Fill each decision's **Commits:** field in .worklog/README.md from the current branch's history
(plus the commits being merged in while a merge is in progress).

A commit can't contain its own hash, so every commit records the hashes of the
earlier commits tagged `Decision: Dn`. The pre-commit hook runs this, so the
worklog never falls behind (and amending is never needed).

    python3 scripts/sync_decision_commits.py           # rewrite the field where it differs
    python3 scripts/sync_decision_commits.py --check   # exit 1 if any field is out of date
    python3 scripts/sync_decision_commits.py --check --allow-pending-head
        # CI: HEAD, and a merge HEAD's second parent, may still be missing from their fields
"""

from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _worklog import HEADING_ID, heading_ids  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
WORKLOG = ROOT / ".worklog" / "README.md"
PENDING = "filled in the next commit"
ENTRY = re.compile(rf"(?ms)^###\s+({HEADING_ID})\..*?(?=^###\s|^##\s|\Z)")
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


def pending_heads() -> frozenset[str]:
    """Commits the checked-out worklog cannot list yet: HEAD itself and, when HEAD is a
    merge, its second parent (the branch merged in, as in GitHub's pull request merge)."""
    revs = (git("rev-parse", "--verify", "-q", rev).strip() for rev in ("HEAD", "HEAD^2"))
    return frozenset(filter(None, revs))


def hashes_for(*numbers: int, skip: frozenset[str] = frozenset()) -> list[str]:
    revs = ["HEAD", *merge_heads()]
    greps = [f"--grep=^Decision: D{n}$" for n in numbers]
    out = git("log", *revs, "--reverse", "--format=%H %h", "--abbrev=7", *greps)
    pairs = (line.split() for line in out.splitlines())
    return [short for full, short in pairs if full not in skip]


def synced(text: str, skip: frozenset[str] = frozenset()) -> str:
    def fix_entry(m: re.Match[str]) -> str:
        hashes = hashes_for(*heading_ids(m.group(1)), skip=skip)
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
        if "--allow-pending-head" in argv and synced(text, pending_heads()) == text:
            return 0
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
