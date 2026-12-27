"""What Postgres would be sent, compiled offline: these tests connect to no server (#258)."""

import re
from collections.abc import Iterator
from typing import cast

import pytest
import sqlalchemy as sa
from alembic import command
from alembic.config import Config
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import event
from sqlalchemy.dialects import postgresql, sqlite
from sqlalchemy.exc import DataError
from sqlalchemy.schema import CreateIndex
from sqlmodel import Session, SQLModel

from app.config import PROJECT_ROOT
from app.db import insert_into
from app.models import CustomSkill
from app.web import MAX_ROW_ID, get_session
from tests.acceptance.test_cap_gap import choose_template
from tests.acceptance.test_cap_path import add_company
from tests.acceptance.test_cap_profile import create_developer

OFFLINE_URL = "postgresql+psycopg://offline.invalid/waystack_test"
PARTIAL_INDEXES = {
    "uq_roadmap_one_active_per_developer": "WHERE is_active",
    "uq_roadmap_one_per_goal_template": "WHERE goal_source = 'TEMPLATE'",
    "ix_paid_call_open": "WHERE status = 'RESERVED'",
    "ix_paid_call_email_fingerprint": "WHERE email_fingerprint IS NOT NULL",
}


def offline_sql(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], direction: str
) -> str:
    monkeypatch.setenv("DATABASE_URL", OFFLINE_URL)
    config = Config(PROJECT_ROOT / "alembic.ini")
    if direction == "upgrade":
        command.upgrade(config, "head", sql=True)
    else:
        command.downgrade(config, "head:base", sql=True)
    return capsys.readouterr().out


def test_the_migrations_write_postgres_sql_from_base_to_head(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    sql = offline_sql(monkeypatch, capsys, "upgrade")

    assert "id SERIAL NOT NULL" in sql
    assert "OR IGNORE" not in sql  # SQLite's own insert-or-ignore
    assert "date('now')" not in sql
    assert "_alembic_tmp_" not in sql  # Postgres alters in place: no table copy
    # An enum type per table would be created twice ("level"), and needs its own ALTER TYPE.
    assert "CREATE TYPE" not in sql
    for name, where in PARTIAL_INDEXES.items():
        assert re.search(rf"CREATE (?:UNIQUE )?INDEX {name} [^;]* {re.escape(where)};", sql), name


def test_the_migrations_write_postgres_sql_back_to_base(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    sql = offline_sql(monkeypatch, capsys, "downgrade")

    assert "DROP TABLE developer" in sql
    assert "_alembic_tmp_" not in sql


def test_no_model_stores_an_enum_as_a_native_database_type() -> None:
    native = [
        str(column)
        for table in SQLModel.metadata.sorted_tables
        for column in table.columns
        if isinstance(column.type, sa.Enum) and column.type.native_enum
    ]

    assert native == []


def test_the_partial_indexes_of_the_models_stay_partial_on_postgres() -> None:
    indexes = {
        str(index.name): str(CreateIndex(index).compile(dialect=postgresql.dialect()))
        for table in SQLModel.metadata.sorted_tables
        for index in table.indexes
    }

    for name, where in PARTIAL_INDEXES.items():
        assert indexes[name].endswith(where)


def test_a_row_id_beyond_a_postgres_integer_is_refused_not_an_error(client: TestClient) -> None:
    create_developer(client)
    assert MAX_ROW_ID == 2_147_483_647
    assert client.delete(f"/api/v1/profile/skills/{MAX_ROW_ID + 1}").status_code == 422


def test_text_the_database_cannot_store_is_refused_without_showing_it(client: TestClient) -> None:
    """Postgres refuses a NUL character in text; SQLite stores it."""

    def refused() -> None:
        raise DataError("INSERT …", {"name": "private words"}, Exception("private words"))

    cast(FastAPI, client.app).dependency_overrides[get_session] = refused

    response = client.get("/account/export", headers={"accept": "text/html"})

    assert response.status_code == 422
    assert "private words" not in response.text


# --- The statements the roadmap module sends, compiled for Postgres --------------------------


@pytest.fixture
def sent(client: TestClient) -> Iterator[list[str]]:
    """Every statement the app executes, as Postgres would get it; an insert with a conflict
    clause (`insert_into`) is SQLite's own here."""
    statements: list[str] = []
    engine = cast(FastAPI, client.app).state.engine

    def compiled(_conn: object, element: sa.sql.ClauseElement, *_: object) -> None:
        dialect = sqlite if isinstance(element, sqlite.Insert) else postgresql
        sql = str(element.compile(dialect=dialect.dialect()))
        statements.append(" ".join(sql.split()))

    event.listen(engine, "before_execute", compiled)
    yield statements
    event.remove(engine, "before_execute", compiled)


def first_lock_and_write(statements: list[str], write: str) -> tuple[int, int]:
    """Where the first row lock and the first `write` are in `statements`."""
    lock = next(i for i, sql in enumerate(statements) if sql.endswith("FOR NO KEY UPDATE"))
    return lock, next(i for i, sql in enumerate(statements) if sql.startswith(write))


def test_a_write_that_first_reads_takes_the_row_lock_first(
    client: TestClient, sent: list[str]
) -> None:
    create_developer(client)

    roadmap = choose_template(client)
    lock, write = first_lock_and_write(sent, "UPDATE roadmap SET is_active")
    assert lock < write
    assert "FROM developer" in sent[lock]

    sent.clear()
    add_company(client, roadmap, "CareLink")
    lock, write = first_lock_and_write(sent, "INSERT INTO target_company")
    assert lock < write
    assert "FROM roadmap" in sent[lock]
    assert "ON CONFLICT (roadmap_id, name_key) DO NOTHING" in sent[write]

    sent.clear()
    client.delete(f"{roadmap}/target-companies/1")
    lock, write = first_lock_and_write(sent, "DELETE FROM target_company")
    assert lock < write
    assert "FROM roadmap" in sent[lock]


def test_the_insert_of_each_database_has_its_own_conflict_clause() -> None:
    with Session(sa.create_engine(OFFLINE_URL)) as session:  # never connects
        insert = insert_into(session, CustomSkill).values(
            developer_id=1, name="Rust", name_key="rust"
        )
        sql = str(insert.on_conflict_do_nothing().compile(dialect=postgresql.dialect()))

    assert isinstance(insert, postgresql.Insert)
    assert "ON CONFLICT DO NOTHING" in sql
