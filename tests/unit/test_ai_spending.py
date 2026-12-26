"""The owner's command that prints what the AI cost: it reads the ledger and changes nothing."""

import subprocess
import sys
from decimal import Decimal
from pathlib import Path

from sqlmodel import create_engine

from app.config import PROJECT_ROOT
from app.db import migrate_to_head
from app.ledger import Ledger
from app.llm.paid_calls import PaidCall


def report(database_url: str, folder: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(PROJECT_ROOT / "scripts" / "ai_spending.py")],
        cwd=folder,  # without an env file
        env={"DATABASE_URL": database_url, "SITE_BUDGET_DAY_USD": "0.80"},
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )


def test_the_command_prints_the_day_the_month_and_the_year_by_kind(
    database_url: str, tmp_path: Path
) -> None:
    engine = create_engine(database_url)
    migrate_to_head(engine)
    Ledger(engine).reserve(PaidCall("search_posts", "tavily", "search", Decimal("0.008")), None)
    engine.dispose()

    result = report(database_url, tmp_path)

    assert result.returncode == 0, result.stderr
    for period in ("Today", "This month", "This year"):
        assert period in result.stdout
    assert result.stdout.count("search_posts") == 3
    assert "0.0080 USD  of 0.80 USD (1%)" in result.stdout


def test_a_database_without_a_ledger_gets_a_plain_message(
    empty_database_url: str, tmp_path: Path
) -> None:
    result = report(empty_database_url, tmp_path)

    assert result.returncode == 1
    assert "has no ledger yet" in result.stderr
    assert "Traceback" not in result.stderr
