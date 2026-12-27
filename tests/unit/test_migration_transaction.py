"""An upgrade or a downgrade that stops midway leaves the database as it was (#260).

Python's sqlite3 starts a transaction at the first data change only: unless one is begun
first, each earlier `ALTER TABLE` stays, and the next start fails on it.
"""

import sqlite3
import subprocess
import sys
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import pytest
import sqlalchemy as sa
from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
from sqlalchemy import Engine, NullPool, event
from sqlalchemy.exc import OperationalError
from sqlmodel import create_engine

from app.config import PROJECT_ROOT, Settings
from app.db import create_db_engine, migrate_to_head
from app.main import create_app

HEAD = "head"
OLD = "8068047102c9"  # several revisions before the one that fails
BEFORE, OWNED = "644cb4f3cda0", "c4e8a17d92b6"
LAST_CHANGE = {  # the last statement of each direction that can still fail
    "upgrade": "uq_custom_skills_developer_id_name_key",
    "downgrade": "CREATE UNIQUE INDEX ix_custom_skills_name_key",
}


def _config() -> Config:
    return Config(PROJECT_ROOT / "alembic.ini")


def _by_the_app(url: str) -> None:
    create_db_engine(url, 5).dispose()


def _by_the_cli(_url: str) -> None:
    command.upgrade(_config(), HEAD)


@pytest.fixture
def url(empty_database_url: str, monkeypatch: pytest.MonkeyPatch) -> str:
    """An empty database, which the `alembic` command finds in the settings."""
    monkeypatch.setenv("DATABASE_URL", empty_database_url)
    return empty_database_url


def _state(url: str) -> dict[str, Any]:
    """The columns, indexes and rows of every table."""
    engine = create_engine(url, poolclass=NullPool)
    with engine.connect() as connection:
        tables = sa.MetaData()
        tables.reflect(connection)
        return {
            name: (
                sorted(column.name for column in table.columns),
                sorted(str(index.name) for index in table.indexes),
                sorted(map(repr, connection.execute(table.select()))),
            )
            for name, table in tables.tables.items()
        }


@contextmanager
def _failing_at(statement: str, error: BaseException) -> Iterator[None]:
    def fail(_conn: object, _cursor: object, sql: str, *_: object) -> None:
        if statement in sql:
            raise error

    event.listen(Engine, "before_cursor_execute", fail)
    try:
        yield
    finally:
        event.remove(Engine, "before_cursor_execute", fail)


def _add_developer(url: str) -> None:
    with create_engine(url, poolclass=NullPool).begin() as connection:
        connection.execute(
            sa.text(
                "INSERT INTO developer (id, display_name, email)"
                " VALUES (1, 'Ada Example', 'ada@example.com')"
            )
        )


@pytest.mark.parametrize("error", [RuntimeError("stop"), KeyboardInterrupt()], ids=repr)
@pytest.mark.parametrize("start", [OLD, BEFORE])
@pytest.mark.parametrize("upgrade", [_by_the_app, _by_the_cli])
def test_an_upgrade_that_stops_midway_changes_nothing_and_can_run_again(
    url: str, upgrade: Callable[[str], None], start: str, error: BaseException
) -> None:
    command.upgrade(_config(), start)
    _add_developer(url)
    before = _state(url)

    with _failing_at(LAST_CHANGE["upgrade"], error), pytest.raises(type(error)):
        upgrade(url)

    assert _state(url) == before
    upgrade(url)
    assert "developer_id" in _state(url)["custom_skills"][0]


@pytest.mark.parametrize("error", [RuntimeError("stop"), KeyboardInterrupt()], ids=repr)
@pytest.mark.parametrize("target", [OLD, BEFORE])
def test_a_downgrade_that_stops_midway_changes_nothing_and_can_run_again(
    url: str, target: str, error: BaseException
) -> None:
    command.upgrade(_config(), OWNED)
    _add_developer(url)
    before = _state(url)

    with _failing_at(LAST_CHANGE["downgrade"], error), pytest.raises(type(error)):
        command.downgrade(_config(), target)

    assert _state(url) == before
    command.downgrade(_config(), target)
    assert "developer_id" not in _state(url)["custom_skills"][0]


def test_the_app_starts_on_a_database_whose_upgrade_was_interrupted(
    settings: Settings, url: str
) -> None:
    settings = settings.model_copy(update={"database_url": url})
    with (
        _failing_at(LAST_CHANGE["upgrade"], KeyboardInterrupt()),
        pytest.raises(KeyboardInterrupt),
    ):
        migrate_to_head(create_engine(settings.database_url, poolclass=NullPool))

    with TestClient(create_app(settings), base_url="http://localhost") as client:
        assert client.get("/api/v1/developers").status_code == 200


@pytest.mark.parametrize("start", [None, OLD])
def test_two_processes_that_start_at_once_both_come_up(tmp_path: Path, start: str | None) -> None:
    """The second waits for the first, then finds nothing left to do."""
    file = tmp_path / "shared.db"
    url = f"sqlite:///{file}"
    if start:
        with create_engine(url, poolclass=NullPool).begin() as connection:
            config = _config()
            config.attributes["connection"] = connection
            command.upgrade(config, start)
    begin = "import sys; from app.db import create_db_engine; create_db_engine(sys.argv[1], 30)"
    holder = sqlite3.connect(file, isolation_level=None)
    holder.execute("BEGIN IMMEDIATE")  # neither can begin before both have started

    processes = [
        subprocess.Popen([sys.executable, "-c", begin, url], cwd=PROJECT_ROOT) for _ in range(2)
    ]
    time.sleep(3)
    assert [process.poll() for process in processes] == [None, None]
    holder.rollback()
    holder.close()

    assert [process.wait(60) for process in processes] == [0, 0]
    assert "developer_id" in _state(url)["custom_skills"][0]


def test_an_upgrade_gives_up_clearly_on_a_locked_file(tmp_path: Path) -> None:
    file = tmp_path / "locked.db"
    holder = sqlite3.connect(file, isolation_level=None)
    holder.execute("BEGIN IMMEDIATE")

    with pytest.raises(OperationalError, match="database is locked"):
        create_db_engine(f"sqlite:///{file}", 0.1)

    holder.rollback()
    holder.close()
    create_db_engine(f"sqlite:///{file}", 0.1).dispose()
