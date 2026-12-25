"""The styling toolchain of the HTMX pages: Tailwind's standalone CLI, no npm, no Pico (D10)."""

import re
import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path

import pytest

from app.config import PROJECT_ROOT

# Generated or third-party trees, and session logs that quote commands verbatim.
SKIPPED = {".git", ".venv", "agent-logs", "__pycache__", ".pytest_cache", ".ruff_cache"}
NPM_COMMAND = re.compile(r"\bnpx\s|\bnpm\s+(install|i|ci|run|exec)\b")


def repo_paths(root: Path = PROJECT_ROOT) -> Iterator[Path]:
    for path in root.iterdir():
        if path.name in SKIPPED:
            continue
        yield path
        if path.is_dir() and not path.is_symlink():
            yield from repo_paths(path)


@pytest.mark.parametrize("folder", ["README.md", "docs", "scripts", "app"])
def test_docs_and_scripts_run_no_npm_command(folder: str) -> None:
    root = PROJECT_ROOT / folder
    files = [root] if root.is_file() else [p for p in repo_paths(root) if p.is_file()]
    offenders = [
        p
        for p in files
        if p.suffix in {".md", ".py", ".sh", ".html"}
        and NPM_COMMAND.search(p.read_text(encoding="utf-8"))
    ]
    assert offenders == []


def test_no_template_or_stylesheet_references_pico() -> None:
    app_files = [p for p in repo_paths(PROJECT_ROOT / "app") if p.suffix in {".html", ".css"}]
    assert [p for p in app_files if "pico" in p.read_text(encoding="utf-8").lower()] == []


@pytest.mark.slow
def test_the_committed_stylesheet_matches_a_fresh_build(tmp_path: Path) -> None:
    """Fails when a template changed but `scripts/build_css.py` was not run again."""
    fresh = tmp_path / "app.css"

    subprocess.run(
        [sys.executable, PROJECT_ROOT / "scripts" / "build_css.py", "--output", fresh],
        check=True,
        capture_output=True,
    )

    committed = PROJECT_ROOT / "app" / "static" / "css" / "app.css"
    assert fresh.read_text(encoding="utf-8") == committed.read_text(encoding="utf-8")
