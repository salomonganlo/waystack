#!/usr/bin/env python3
"""The hackathon rules (docs/CHALLENGE.md), kept after the contest as a check of the basics.

The worklog needs no trailers and no Commits lines.

    --brief    one-screen status for the SessionStart hook (never fails)
    (default)  fails only on hard rules: leaks, secrets, worklog of 500 lines or more, wrong stack
    --final    every submission-checklist item must pass (run via /submission-check)
    --skip-leaks  leave out the leak check, where check_leaks.py runs on its own

Used by: SessionStart hook, .githooks/pre-push, /submission-check, submission-auditor.
Standard library only, so it runs before the app's environment exists.
"""

from __future__ import annotations

import re
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import check_leaks as leak_check  # noqa: E402
from _worklog import FIELDS, HEADING, heading_ids, is_compact  # noqa: E402
from check_node_files import misplaced  # noqa: E402

WORKLOG = ROOT / ".worklog" / "README.md"
WORKLOG_LIMIT = 500  # the contest's limit was 200; raised after it ended (ADR 0001)
CAPABILITIES = ("profile", "gap", "path", "progress", "agent")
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
    problems = leak_check.problems(ROOT, leak_check.tree_items(ROOT))
    return Result(
        "No secrets, emails, paths or account IDs in repo or logs",
        not problems,
        "; ".join(problems[:5]) + (" …" if len(problems) > 5 else ""),
        hard=True,
    )


def check_stack() -> Result:
    names = (p.relative_to(ROOT).as_posix() for p in repo_files())
    bad = [name for name in names if misplaced(name)]
    return Result(
        "Python stack (Node/TS sources in frontend/ only)", not bad, ", ".join(bad[:5]), hard=True
    )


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


def decision_ids(text: str) -> list[int]:
    return [n for h in HEADING.findall(text) for n in heading_ids(h)]


def check_worklog(final: bool) -> list[Result]:
    text = worklog_text()
    lines = len(text.splitlines())  # as `wc -l` counts them
    ids = decision_ids(text)
    res = [
        Result(f"Worklog under {WORKLOG_LIMIT} lines ({lines})", lines < WORKLOG_LIMIT, hard=True),
    ]
    res.append(
        Result(
            "Decision IDs D1..Dn with no gaps or duplicates",
            sorted(ids) == list(range(1, len(ids) + 1)),  # a merged entry may break the order
            f"found {ids}",
        )
    )
    incomplete: list[str] = []
    loose: list[str] = []
    # Same pattern on both sides, so same length; no strict= (hooks may run on Python 3.9).
    headings = [re.sub(r"\s+", " ", h) for h in HEADING.findall(text)]
    for name, block in zip(headings, HEADING.split(text)[2::2]):
        missing = [f for f in FIELDS if not re.search(rf"\*\*{re.escape(f)}:\*\*\s*\S", block)]
        opts = re.search(r"\*\*Options considered:\*\*(.*)", block)
        if opts and len(re.split(r";|\bvs\.?\b|\bor\b|,", opts.group(1))) < 2:
            missing.append("≥2 options")
        if missing:
            incomplete.append(f"{name}: {', '.join(missing)}")
        if not is_compact(block.split("\n", 1)[-1]):
            loose.append(name)
    res.append(
        Result("Every decision has all template fields", not incomplete, "; ".join(incomplete))
    )
    res.append(Result("Every decision uses the compact layout", not loose, ", ".join(loose)))
    if git("rev-parse", "--verify", "-q", "HEAD"):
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


def run(mode: str, *, leaks: bool = True) -> int:
    final = mode == "final"
    results = [
        *([check_leaks()] if leaks else []),
        check_stack(),
        *check_readme(),
        *check_worklog(final),
        check_capabilities(),
        check_logs(),
        check_remote(),
    ]
    if mode == "brief":
        bad = [r for r in results if not r.ok]
        print(f"Submission checks: {len(results) - len(bad)}/{len(results)} passing.")
        if not leaks:
            print("Leaks are checked at commit, at push and in CI (scripts/check_leaks.py).")
        for r in bad:
            print(f"  {'❌' if r.hard else '·'} {r.name}" + (f" — {r.detail}" if r.detail else ""))
        return 0
    failed = False
    for r in results:
        blocking = r.hard or final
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


def main(args: list[str]) -> int:
    mode = "brief" if "--brief" in args else "final" if "--final" in args else "default"
    # The session-start status must stay quick, whatever the size of the logs.
    return run(mode, leaks=mode != "brief" and "--skip-leaks" not in args)


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
