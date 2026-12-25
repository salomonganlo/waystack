#!/usr/bin/env python3
"""Export redacted Claude Code session logs into agent-logs/.

Hook usage (JSON on stdin):
  SessionEnd   -> exports the session that just ended
  SessionStart -> --catch-up: exports every session of this project that
                  changed since its last export (covers crashes and kills),
                  for at most CATCH_UP_SECONDS; the next start does the rest
Manual:
  python3 .claude/hooks/export_session_log.py --all

Output files carry no session UUIDs: agent-logs/<date>-<n>.jsonl, with
subagent transcripts in agent-logs/<date>-<n>/subagent-<k>.jsonl.
The sid -> file map lives in .claude/tmp/ (gitignored).
"""

from __future__ import annotations

import json
import os
import re
import sys
import time
from pathlib import Path

PROJECT = Path(os.environ.get("CLAUDE_PROJECT_DIR") or Path(__file__).resolve().parents[2])
sys.path.insert(0, str(PROJECT / "scripts"))
from redact_logs import redact_file  # noqa: E402

OUT = PROJECT / "agent-logs"
STATE = PROJECT / ".claude" / "tmp" / "exported.json"
CATCH_UP_SECONDS = 25  # well within the SessionStart hook's timeout (.claude/settings.json)


def _project_log_dir() -> Path:
    encoded = re.sub(r"[^A-Za-z0-9]", "-", str(PROJECT))
    return Path.home() / ".claude" / "projects" / encoded


def _first_date(path: Path) -> str:
    with path.open(encoding="utf-8", errors="replace") as f:
        for line in f:
            m = re.search(r'"timestamp"\s*:\s*"(\d{4}-\d{2}-\d{2})', line)
            if m:
                return m.group(1)
    return "undated"


def _load_state() -> dict[str, dict[str, float | str]]:
    try:
        return json.loads(STATE.read_text())
    except (OSError, json.JSONDecodeError):
        return {}


def _save_state(state: dict[str, dict[str, float | str]]) -> None:
    STATE.parent.mkdir(parents=True, exist_ok=True)
    STATE.write_text(json.dumps(state, indent=2))


def _next_name(state: dict[str, dict[str, float | str]], date: str) -> str:
    used = {str(v["name"]) for v in state.values()}
    n = 1
    while f"{date}-{n}" in used:
        n += 1
    return f"{date}-{n}"


def export(transcript: Path, state: dict[str, dict[str, float | str]], *, force: bool = False) -> str | None:
    if not transcript.is_file() or transcript.stat().st_size == 0:
        return None
    sid = transcript.stem
    mtime = transcript.stat().st_mtime
    entry = state.get(sid)
    if entry and not force and float(entry["mtime"]) >= mtime:
        return None
    name = str(entry["name"]) if entry else _next_name(state, _first_date(transcript))
    redact_file(transcript, OUT / f"{name}.jsonl")
    sub_dir = transcript.with_suffix("") / "subagents"
    if sub_dir.is_dir():
        for k, sub in enumerate(sorted(sub_dir.glob("*.jsonl")), start=1):
            redact_file(sub, OUT / name / f"subagent-{k}.jsonl")
    state[sid] = {"name": name, "mtime": mtime}
    return name


def main() -> int:
    args = sys.argv[1:]
    state = _load_state()
    done: list[str] = []
    if "--all" in args or "--catch-up" in args:
        log_dir = _project_log_dir()
        started = time.monotonic()
        for t in sorted(log_dir.glob("*.jsonl"), key=lambda p: p.stat().st_mtime):
            if (name := export(t, state, force="--force" in args)) is not None:
                done.append(name)
                _save_state(state)  # a killed run keeps what it did
                if "--catch-up" in args and time.monotonic() - started >= CATCH_UP_SECONDS:
                    break
    else:
        try:
            payload = json.load(sys.stdin)
        except json.JSONDecodeError:
            payload = {}
        tp = payload.get("transcript_path")
        if tp and (name := export(Path(tp).expanduser(), state)) is not None:
            done.append(name)
    _save_state(state)
    if done and "--quiet" not in args:
        print(f"Exported redacted session logs: {', '.join(done)} (agent-logs/). Commit them with your next commit.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
