"""The engine: a write waits for a lock held by another instead of failing at once."""

from pathlib import Path

import pytest
from sqlalchemy import text

from app.db import connect_args, create_db_engine
from tests.conftest import isolated_settings


def test_the_engine_waits_for_a_locked_database_as_long_as_the_settings_say(
    tmp_path: Path,
) -> None:
    settings = isolated_settings(
        database_url=f"sqlite:///{tmp_path / 'busy.db'}", database_busy_timeout_seconds=2.5
    )
    engine = create_db_engine(settings.database_url, settings.database_busy_timeout_seconds)

    with engine.connect() as connection:
        assert connection.execute(text("PRAGMA busy_timeout")).scalar_one() == 2500
    engine.dispose()


def test_a_postgres_write_waits_as_long_and_reads_the_clock_in_utc() -> None:
    args = connect_args("postgresql+psycopg://offline.invalid/waystack_test", 2.5)

    assert args == {"options": "-c lock_timeout=2500 -c timezone=UTC"}


def test_a_very_short_wait_never_becomes_no_limit() -> None:
    """Postgres reads `lock_timeout=0` as "wait for ever"."""
    args = connect_args("postgresql+psycopg://offline.invalid/waystack_test", 0.0001)

    assert "lock_timeout=1 " in args["options"]


def test_a_database_that_is_neither_sqlite_nor_postgres_is_refused() -> None:
    with pytest.raises(ValueError, match="SQLite or Postgres"):
        connect_args("mysql://offline.invalid/waystack_test", 2.5)
