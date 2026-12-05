#!/usr/bin/env python3
"""commit-msg check for the worklog's decision trailers.

Rules (.worklog/README.md):
  - a commit that carries out a decision ends with `Decision: Dn` (one line per decision)
  - the Decision lines are the *last* lines of the message
  - Dn must already be logged in .worklog/README.md (in this commit or an earlier one)

    python3 scripts/validate_decision_trailer.py <commit-msg-file>
"""

from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _worklog import HEADING, heading_ids  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
TRAILER = re.compile(r"^Decision:\s*D(\d+)\s*$")


def staged_worklog() -> str:
    out = subprocess.run(["git", "show", ":.worklog/README.md"], cwd=ROOT,
                         capture_output=True, text=True, check=False)
    if out.returncode == 0:
        return out.stdout
    path = ROOT / ".worklog" / "README.md"
    return path.read_text(encoding="utf-8") if path.exists() else ""


def main(msg_file: str) -> int:
    raw = Path(msg_file).read_text(encoding="utf-8")
    lines = [ln.rstrip() for ln in raw.splitlines()
             if not ln.startswith("#") and not ln.startswith("# ------------------------ >8")]
    while lines and not lines[-1]:
        lines.pop()
    decision_idx = [i for i, ln in enumerate(lines) if ln.lower().startswith("decision")]
    if not decision_idx:
        return 0
    errors: list[str] = []
    for i in decision_idx:
        if not TRAILER.match(lines[i]):
            errors.append(f"malformed trailer {lines[i]!r}; use exactly 'Decision: D4'")
    first = decision_idx[0]
    if decision_idx != list(range(first, len(lines))):
        errors.append("Decision: lines must be the last lines of the message "
                      "(nothing after them, not even Co-Authored-By)")
    logged = {n for h in HEADING.findall(staged_worklog()) for n in heading_ids(h)}
    for i in decision_idx:
        m = TRAILER.match(lines[i])
        if m and int(m.group(1)) not in logged:
            errors.append(f"D{m.group(1)} is not in .worklog/README.md — log it in this commit "
                          "or an earlier one (use /decision)")
    for e in errors:
        print(f"commit-msg: {e}", file=sys.stderr)
    return 1 if errors else 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1]))
