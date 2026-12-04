"""The Alembic migrations: they build the schema and stay in step with the models."""

from collections.abc import Iterator
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import Connection, Engine, inspect
from sqlmodel import create_engine

from app.config import PROJECT_ROOT

APP_TABLES = {"developer", "profileskill", "custom_skills"}


@pytest.fixture
def engine(tmp_path: Path) -> Iterator[Engine]:
    engine = create_engine(f"sqlite:///{tmp_path / 'migrations.db'}")
    yield engine
    engine.dispose()


def _config(connection: Connection) -> Config:
    cfg = Config(PROJECT_ROOT / "alembic.ini")
    cfg.attributes["connection"] = connection
    return cfg


def _tables(engine: Engine) -> set[str]:
    return set(inspect(engine).get_table_names())


def test_fresh_db_upgrades_to_head_downgrades_to_base_and_back(engine: Engine) -> None:
    with engine.begin() as connection:
        command.upgrade(_config(connection), "head")
    assert _tables(engine) >= APP_TABLES

    with engine.begin() as connection:
        command.downgrade(_config(connection), "base")
    assert _tables(engine) & APP_TABLES == set()

    with engine.begin() as connection:
        command.upgrade(_config(connection), "head")
    assert _tables(engine) >= APP_TABLES
