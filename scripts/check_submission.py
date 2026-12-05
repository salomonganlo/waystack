#!/usr/bin/env python3
"""Single source of truth for the hackathon rules (docs/CHALLENGE.md, .worklog/README.md).

    --brief    one-screen status for the SessionStart hook (never fails)
    (default)  fails only on hard rules: leaks, secrets, worklog > 200 lines, wrong stack
    --final    every submission-checklist item must pass (run via /submission-check)

Used by: SessionStart hook, .githooks/pre-push, /submission-check, submission-auditor.
Standard library only, so it runs before the app's environment exists.
"""

from __future__ import annotations

import re
import subprocess
import sys
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
from _leaks import find_leaks  # noqa: E402

DEADLINE = datetime(2026, 12, 9, 8, 0, tzinfo=timezone.utc)  # Wed 9 Dec 09:00 CET
WORKLOG = ROOT / ".worklog" / "README.md"
WORKLOG_LIMIT = 200  # docs/CHALLENGE.md: "keep it under 200 lines"
WORKLOG_ROOM = 15  # warn when fewer lines than this are left for new decisions
CAPABILITIES = ("profile", "gap", "path", "progress", "agent")
FIELDS = (
    "When",
    "Area",
    "Context",
    "Options considered",
    "Choice",
    "Why",
    "Agent's role",
    "Commits",
    "Looking back",
)
SKIP_DIRS = {
    ".git",
    ".venv",
    "node_modules",
    "__pycache__",
    ".pytest_cache",
    ".ruff_cache",
    ".claude/tmp",
}


@dataclass
class Result:
    name: str
    ok: bool
    detail: str = ""
    hard: bool = False  # hard = fails the default mode too, not only --final
    advisory: bool = False  # advisory = only ever a warning, even in --final


def git(*args: str) -> str:
    try:
        return subprocess.run(
            ["git", *args], cwd=ROOT, capture_output=True, text=True, timeout=20, check=False
        ).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return ""


def repo_files() -> list[Path]:
    listed = git("ls-files", "--cached", "--others", "--exclude-standard")
    paths = (
        [ROOT / p for p in listed.splitlines()]
        if listed
        else [p for p in ROOT.rglob("*") if p.is_file()]
    )
    return [
        p
        for p in paths
        if p.is_file() and not any(part in SKIP_DIRS for part in p.relative_to(ROOT).parts)
    ]


def check_leaks() -> Result:
    problems: list[str] = []
    for path in repo_files():
        rel = path.relative_to(ROOT).as_posix()
        if (
            path.suffix in {".png", ".jpg", ".gif", ".ico", ".db", ".sqlite"}
            or path.stat().st_size > 5_000_000
        ):
            continue
        text = path.read_text(encoding="utf-8", errors="replace")
        personal = rel.startswith(("agent-logs/", ".worklog/")) or rel.endswith(".md")
        leaks = find_leaks(text, personal=personal)
        if rel.startswith("agent-logs/") and re.search(
            r'"(accountUuid|organizationUuid|sessionId)"', text
        ):
            leaks.append("account/session id field")
        problems += [f"{rel}: {leak}" for leak in leaks]
    return Result(
        "No secrets, emails, paths or account IDs in repo or logs",
        not problems,
        "; ".join(problems[:5]) + (" …" if len(problems) > 5 else ""),
        hard=True,
    )


def check_stack() -> Result:
    bad = [
        p.relative_to(ROOT).as_posix()
        for p in repo_files()
        if p.name == "package.json" or p.suffix in {".ts", ".tsx", ".jsx"}
    ]
    return Result("Python-only stack (no Node/TS sources)", not bad, ", ".join(bad[:5]), hard=True)


def check_readme() -> list[Result]:
    readme = ROOT / "README.md"
    text = readme.read_text(encoding="utf-8") if readme.exists() else ""
    return [
        Result("README names the stack (Python)", bool(re.search(r"(?im)^.*stack.*python", text))),
        Result(
            "README explains how to run locally",
            bool(re.search(r"(?im)^#+\s*run(ning)?\b.*local", text)) and "TODO" not in text,
            "add a '## Run locally' section without TODOs",
        ),
    ]


def worklog_text() -> str:
    return WORKLOG.read_text(encoding="utf-8") if WORKLOG.exists() else ""


# A heading may name several IDs ("### D10 + D12. Title"): one entry that carries them all.
HEADING = re.compile(r"(?m)^###\s+(D\d+(?:\s*\+\s*D\d+)*)\.")


def decision_ids(text: str) -> list[int]:
    return [int(n) for h in HEADING.findall(text) for n in re.findall(r"\d+", h)]


def untraced_decisions(ids: list[int]) -> list[str]:
    """Decisions with no `Decision: Dn` commit on this branch (unmerged branches don't count)."""
    return [f"D{n}" for n in ids if not git("log", "HEAD", "--oneline", f"--grep=^Decision: D{n}$")]


def check_worklog(final: bool) -> list[Result]:
    text = worklog_text()
    lines = len(text.splitlines())  # as `wc -l` counts them
    left = WORKLOG_LIMIT - lines
    ids = decision_ids(text)
    res = [
        Result(f"Worklog under {WORKLOG_LIMIT} lines ({lines})", lines < WORKLOG_LIMIT, hard=True),
        Result(
            f"Worklog has room for new decisions "
            f"({lines} lines, {left} left before {WORKLOG_LIMIT})",
            left >= WORKLOG_ROOM,
            f"fewer than {WORKLOG_ROOM} lines left: tighten non-decision text "
            "before the next /decision",
            advisory=True,
        ),
    ]
    res.append(
        Result(
            "Decision IDs D1..Dn with no gaps or duplicates",
            sorted(ids) == list(range(1, len(ids) + 1)),  # a merged entry may break the order
            f"found {ids}",
        )
    )
    incomplete: list[str] = []
    # Same pattern on both sides, so same length; no strict= (hooks may run on Python 3.9).
    headings = [re.sub(r"\s+", " ", h) for h in HEADING.findall(text)]
    for name, block in zip(headings, HEADING.split(text)[2::2]):
        missing = [f for f in FIELDS if not re.search(rf"\*\*{re.escape(f)}:\*\*\s*\S", block)]
        opts = re.search(r"\*\*Options considered:\*\*(.*)", block)
        if opts and len(re.split(r";|\bvs\.?\b|\bor\b|,", opts.group(1))) < 2:
            missing.append("≥2 options")
        if missing:
            incomplete.append(f"{name}: {', '.join(missing)}")
    res.append(
        Result("Every decision has all template fields", not incomplete, "; ".join(incomplete))
    )
    if git("rev-parse", "--verify", "-q", "HEAD"):
        untraced = untraced_decisions(ids)
        res.append(
            Result(
                "Every decision has a commit with its trailer",
                not untraced,
                "no commit yet for " + ", ".join(untraced),
            )
        )
        stale = subprocess.run(
            [sys.executable, str(ROOT / "scripts" / "sync_decision_commits.py"), "--check"],
            cwd=ROOT,
            capture_output=True,
            check=False,
        ).returncode
        res.append(
            Result(
                "Worklog Commits fields match git history",
                stale == 0,
                "run python3 scripts/sync_decision_commits.py",
            )
        )
        days = set(
            git("log", "--format=%ad", "--date=short", "--", ".worklog/README.md").splitlines()
        )
        res.append(
            Result(
                f"Worklog grows over the days ({len(days)} day(s) so far, need ≥3)",
                len(days) >= 3 or not final,
            )
        )
    res.append(Result("Worklog example block deleted", "### Example" not in text))
    about = re.search(r"## About your build(.*?)##", text, re.S)
    empty_rows = (
        re.findall(r"(?m)^\|\s*([^|]*[A-Za-z][^|]*?)\s*\|\s*\|\s*$", about.group(1))
        if about
        else ["table"]
    )
    res.append(
        Result(
            "Worklog 'About your build' table filled",
            not empty_rows and "TODO" not in (about.group(1) if about else "TODO"),
            ", ".join(empty_rows) or "contains TODO",
        )
    )
    return res


def check_capabilities() -> Result:
    missing = [
        c for c in CAPABILITIES if not (ROOT / "tests" / "acceptance" / f"test_cap_{c}.py").exists()
    ]
    return Result(
        "Acceptance test for each of the 5 core capabilities",
        not missing,
        "missing: " + ", ".join(missing),
    )


def check_logs() -> Result:
    logs = list((ROOT / "agent-logs").glob("*.jsonl"))
    return Result(f"Session logs exported ({len(logs)} file(s))", bool(logs))


def check_remote() -> Result:
    url = git("remote", "get-url", "origin")
    return Result("Public GitHub remote 'origin' set", "github.com" in url, url or "no origin")


def run(mode: str) -> int:
    final = mode == "final"
    results = [
        check_leaks(),
        check_stack(),
        *check_readme(),
        *check_worklog(final),
        check_capabilities(),
        check_logs(),
        check_remote(),
    ]
    left = DEADLINE - datetime.now(timezone.utc)
    if mode == "brief":
        bad = [r for r in results if not r.ok]
        hours = max(left, timedelta(0)).total_seconds() / 3600
        print(f"Deadline Wed 9 Dec 09:00 CET: {hours:.0f}h left (aim to submit Tue 8 Dec).")
        print(f"Submission checks: {len(results) - len(bad)}/{len(results)} passing.")
        for r in bad:
            print(f"  {'❌' if r.hard else '·'} {r.name}" + (f" — {r.detail}" if r.detail else ""))
        return 0
    failed = False
    for r in results:
        blocking = r.hard or (final and not r.advisory)
        mark = "✅" if r.ok else ("❌" if blocking else "⚠️ ")
        print(f"{mark} {r.name}" + ("" if r.ok or not r.detail else f" — {r.detail}"))
        failed |= (not r.ok) and blocking
    if final:
        print(
            "\nManual items (not checkable here): demo video ≤3 min, screen recording only, all 5 "
            "capabilities + each extension on screen, link sent; stack entered in the form; "
            "repo public; submitted in the Proxify Hackathons app before the deadline."
        )
    return 1 if failed else 0


if __name__ == "__main__":
    arg = sys.argv[1] if len(sys.argv) > 1 else ""
    raise SystemExit(run({"--brief": "brief", "--final": "final"}.get(arg, "default")))
