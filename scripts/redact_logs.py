#!/usr/bin/env python3
"""Redact a Claude Code transcript (JSONL) so it can be committed.

README rule: "Remove paths, emails and account IDs from your logs".

    python3 scripts/redact_logs.py IN.jsonl OUT.jsonl
    python3 scripts/redact_logs.py --check agent-logs/   # exit 1 if anything leaks
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _leaks import find_leaks, redact_text  # noqa: E402

# Identifiers that tie a log to an account, a session or a machine.
DROP_KEYS = {
    "accountUuid",
    "organizationUuid",
    "userID",
    "userId",
    "emailAddress",
    "sessionId",
    "session_id",
    "requestId",
    "promptId",
    "messageId",
    "slug",
    "gitBranch",
    "leafUuid",
}
# Whole entries with no value for reviewers and full file backups.
DROP_TYPES = {"file-history-snapshot"}


def _clean(value: Any) -> Any:
    if isinstance(value, str):
        return redact_text(value)
    if isinstance(value, list):
        return [_clean(v) for v in value]
    if isinstance(value, dict):
        return {redact_text(k): _clean(v) for k, v in value.items() if k not in DROP_KEYS}
    return value


def redact_file(src: Path, dst: Path) -> int:
    """Write a redacted copy of src to dst. Return the number of entries kept."""
    kept = 0
    dst.parent.mkdir(parents=True, exist_ok=True)
    with src.open(encoding="utf-8", errors="replace") as fin, dst.open("w", encoding="utf-8") as fout:
        for line in fin:
            line = line.strip()
            if not line:
                continue
            try:
                entry = json.loads(line)
            except json.JSONDecodeError:
                fout.write(json.dumps({"type": "unparsed", "text": redact_text(line)}) + "\n")
                kept += 1
                continue
            if isinstance(entry, dict) and entry.get("type") in DROP_TYPES:
                continue
            fout.write(json.dumps(_clean(entry), ensure_ascii=False) + "\n")
            kept += 1
    return kept


def check_tree(root: Path) -> list[str]:
    problems: list[str] = []
    for path in sorted(root.rglob("*")):
        if not path.is_file():
            continue
        text = path.read_text(encoding="utf-8", errors="replace")
        problems += [f"{path}: {leak}" for leak in find_leaks(text)]
        if any(k in text for k in ('"accountUuid"', '"organizationUuid"', '"sessionId"')):
            problems.append(f"{path}: account or session id field")
    return problems


def main(argv: list[str]) -> int:
    if len(argv) == 2 and argv[0] == "--check":
        problems = check_tree(Path(argv[1]))
        for p in problems:
            print(f"LEAK {p}", file=sys.stderr)
        return 1 if problems else 0
    if len(argv) == 2:
        n = redact_file(Path(argv[0]), Path(argv[1]))
        print(f"redacted {n} entries -> {argv[1]}")
        return 0
    print(__doc__, file=sys.stderr)
    return 2


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
