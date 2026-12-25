"""Agent skills give commands that work (#150)."""

from pathlib import Path

import pytest

from app.config import PROJECT_ROOT

SKILL_DIRS = (PROJECT_ROOT / ".claude" / "skills", PROJECT_ROOT / ".agents" / "skills")


def _skill_files() -> list[Path]:
    return sorted({path.resolve() for root in SKILL_DIRS for path in root.rglob("*.md")})


def test_skills_are_found() -> None:
    assert len(_skill_files()) > 10


@pytest.mark.parametrize(
    "path", _skill_files(), ids=lambda path: str(path.relative_to(PROJECT_ROOT))
)
def test_no_skill_runs_the_seed_module(path: Path) -> None:
    """`app/seed.py` has no `__main__`, so `python -m app.seed` fails; `make seed` works."""
    assert "python -m app.seed" not in path.read_text(encoding="utf-8")
