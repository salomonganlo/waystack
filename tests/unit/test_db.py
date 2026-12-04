"""The engine: SQLite waits for a lock held by another write instead of failing at once."""

from pathlib import Path

from sqlalchemy import text

from app.db import create_db_engine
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
