"""Where the suite's databases come from: a SQLite file per test, or, when
`TEST_DATABASE_URL` names one, a Postgres database per test (#258).

On Postgres the migrations run once, into a template database; each test gets its own copy
of it, dropped afterwards. The server's role needs CREATEDB. Every database the suite makes
starts with the name in `TEST_DATABASE_URL`, and no other name is ever opened.
"""

import os
import re
import threading
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from uuid import uuid4

import pytest
from sqlalchemy import URL, Engine, NullPool, event, inspect, text
from sqlalchemy.engine import make_url
from sqlmodel import create_engine

from app.db import THIS_MACHINE, not_plainly_local

TEST_DATABASE_NAME = re.compile(r"waystack_test(_[a-z0-9_]+)?")


def is_test_database(name: object) -> bool:
    return isinstance(name, str) and TEST_DATABASE_NAME.fullmatch(name) is not None


def opens_a_test_database(connection: Mapping[str, object]) -> bool:
    """Whether these libpq parameters, as the driver gets them, open a test database here."""
    return (
        is_test_database(connection.get("dbname"))
        and connection.get("host") in THIS_MACHINE
        and connection.keys().isdisjoint({"hostaddr", "service"})
    )


def postgres_test_server(value: str) -> URL | None:
    """The Postgres of `TEST_DATABASE_URL`; None when it is empty (SQLite). Any database but
    a `waystack_test` one on this machine is refused, before anything connects to it."""
    if not value:
        return None
    url = make_url(value)
    if url.get_backend_name() != "postgresql":
        raise pytest.UsageError("TEST_DATABASE_URL must be a postgresql+psycopg:// address")
    if not is_test_database(url.database):
        raise pytest.UsageError(
            "TEST_DATABASE_URL must name the database waystack_test or waystack_test_<x>,"
            f" not {url.database!r}"
        )
    if reason := not_plainly_local(url):
        raise pytest.UsageError(f"TEST_DATABASE_URL is refused: {reason}")
    return url


SERVER = postgres_test_server(os.environ.get("TEST_DATABASE_URL", ""))
needs_postgres = pytest.mark.skipif(
    SERVER is None, reason="needs Postgres: set TEST_DATABASE_URL (`make test-postgres`)"
)


def _on_server(server: URL, statement: str) -> None:
    """Run a statement that Postgres refuses inside a transaction (CREATE, DROP DATABASE)."""
    engine = create_engine(server, poolclass=NullPool, isolation_level="AUTOCOMMIT")
    with engine.connect() as connection:
        connection.execute(text(statement))


@contextmanager
def postgres_database(server: URL, template: str = "template1") -> Iterator[URL]:
    """A new database copied from `template`, dropped at the end with any open connection."""
    name = f"{server.database}_{uuid4().hex[:12]}"
    assert is_test_database(name)
    _on_server(server, f'CREATE DATABASE "{name}" TEMPLATE "{template}"')
    try:
        yield server.set(database=name)
    finally:
        _on_server(server, f'DROP DATABASE "{name}" WITH (FORCE)')


def as_text(url: URL) -> str:
    return url.render_as_string(hide_password=False)


def another_connection(engine: Engine) -> Engine:
    """An engine of its own on the same database, for what another request does meanwhile:
    it never waits for a lock."""
    no_wait = (
        {"options": "-c lock_timeout=1"} if engine.dialect.name == "postgresql" else {"timeout": 0}
    )
    return create_engine(engine.url, poolclass=NullPool, connect_args=no_wait)


def write_at_once(engine: Engine) -> None:
    """Commit a write from another connection that never waits for a lock: it fails while any
    request holds a write transaction open. SQLite locks the whole database for a write; on
    Postgres, locking every table asks the same question."""
    with another_connection(engine).begin() as other:
        if other.dialect.name == "postgresql":
            tables = ", ".join(f'"{name}"' for name in inspect(other).get_table_names())
            other.execute(text(f"LOCK TABLE {tables} IN EXCLUSIVE MODE NOWAIT"))
        other.execute(text("UPDATE developer SET display_name = display_name"))


def stored_rows(
    engine: Engine, *, without: str | None = None
) -> dict[str, list[tuple[object, ...]]]:
    """Every row of every table, by its first column, leaving out the column `without`."""
    with engine.connect() as connection:
        schema = inspect(connection)
        columns = {
            name: [f'"{c["name"]}"' for c in schema.get_columns(name) if c["name"] != without]
            for name in schema.get_table_names()
        }
        return {
            name: [
                tuple(row)
                for row in connection.execute(
                    text(f'SELECT {", ".join(kept)} FROM "{name}" ORDER BY 1')
                )
            ]
            for name, kept in columns.items()
        }


@contextmanager
def first_writes_together(engine: Engine, threads: int = 2) -> Iterator[None]:
    """Hold each thread at its first write (or row lock, on Postgres) until all `threads` are
    at theirs: every one has then read what it needs before any has written."""
    together = threading.Barrier(threads, timeout=5)
    met = threading.local()

    def at_a_write(_conn: object, _cursor: object, statement: str, *_: object) -> None:
        writes = statement.startswith(("INSERT", "UPDATE", "DELETE")) or statement.endswith(
            "FOR NO KEY UPDATE"
        )
        if writes and not getattr(met, "yes", False):
            met.yes = True
            together.wait()

    event.listen(engine, "before_cursor_execute", at_a_write)
    try:
        yield
    finally:
        event.remove(engine, "before_cursor_execute", at_a_write)
