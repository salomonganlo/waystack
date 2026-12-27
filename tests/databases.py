"""Where the suite's databases come from: a SQLite file per test, or, when
`TEST_DATABASE_URL` names one, a Postgres database per test (#258).

On Postgres the migrations run once, into a template database; each test gets its own copy
of it, dropped afterwards. The server's role needs CREATEDB. Several processes can run at once
(`pytest -n 4`), each with its own template. Every database the suite makes
starts with the name in `TEST_DATABASE_URL`, and no other name is ever opened.
"""

import os
import re
import threading
import time
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from itertools import count
from typing import Self
from uuid import uuid4

import pytest
from psycopg.errors import ObjectInUse
from sqlalchemy import URL, Connection, Engine, NullPool, event, inspect, text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import OperationalError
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


class TestRun:
    """One pytest process on the server: every database it makes, `<base>_<run>_<n>`.

    It holds an advisory lock on its run for as long as it lives. A killed run loses its lock
    with its connection, and the next run drops what it left behind.
    """

    __test__ = False  # not a test class, whatever its name

    def __init__(self, server: URL, lock: Connection, run: str) -> None:
        self._server, self._lock, self._run = server, lock, run
        self._numbers = count(1)

    @classmethod
    @contextmanager
    def on(cls, server: URL) -> Iterator[Self]:
        engine = create_engine(server, poolclass=NullPool, isolation_level="AUTOCOMMIT")
        with engine.connect() as lock:
            run = cls(server, lock, uuid4().hex[:8])
            assert run.is_free(run._run)  # and now taken
            run.drop_left_behind()
            yield run

    def is_free(self, run: str) -> bool:
        """Take the lock of `run`, unless a live process holds it."""
        taken = self._lock.execute(text("SELECT pg_try_advisory_lock(:key)"), {"key": int(run, 16)})
        return bool(taken.scalar_one())

    def drop_left_behind(self) -> None:
        """Drop the databases of runs that no longer live."""
        name = re.compile(rf"{self._server.database}_([0-9a-f]{{8}})_\d+")
        for database in self._lock.execute(text("SELECT datname FROM pg_database")).scalars().all():
            match = name.fullmatch(database)
            if match and match[1] != self._run and self.is_free(match[1]):
                self._drop(database)

    @contextmanager
    def database(self, template: str = "template1") -> Iterator[URL]:
        """A new database copied from `template`, dropped at the end with any open connection."""
        name = f"{self._server.database}_{self._run}_{next(self._numbers)}"
        assert is_test_database(name)
        self._lock.execute(text(f'CREATE DATABASE "{name}" TEMPLATE "{template}"'))
        try:
            yield self._server.set(database=name)
        finally:
            self._drop(name)

    def _drop(self, name: str) -> None:
        """Drop it with any open connection, also one that opens, or is slow to end, meanwhile."""
        attempts = 3
        for attempt in range(1, attempts + 1):
            self._end_connections(name)
            try:
                # Not WITH (FORCE): it fails when the server's own autovacuum is in the database,
                # which a plain DROP waits out. It waits 5 s for the others, then refuses.
                self._lock.execute(text(f'DROP DATABASE IF EXISTS "{name}"'))
                return
            except OperationalError as error:
                if attempt == attempts or not isinstance(error.orig, ObjectInUse):
                    error.add_note(f"Connected to it: {self._connections(name)}")
                    raise

    def _end_connections(self, name: str) -> None:
        self._lock.execute(
            text(
                "SELECT pg_terminate_backend(pid) FROM pg_stat_activity"
                " WHERE datname = :name AND usename = current_user"
            ),
            {"name": name},
        )

    def _connections(self, name: str) -> list[str]:
        found = self._lock.execute(
            text(
                "SELECT concat_ws(', ', backend_type, usename, state, wait_event, left(query, 200))"
                " FROM pg_stat_activity WHERE datname = :name"
            ),
            {"name": name},
        )
        return list(found.scalars())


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
def first_writes_together(
    engine: Engine,
    threads: int = 2,
    *,
    pause_between_writes: float = 0.0,
    leads: Callable[[], bool] | None = None,
    decides: Callable[[str], bool] = lambda _: True,
) -> Iterator[None]:
    """Hold each thread at its first write (or row lock, on Postgres) until all `threads` are
    at theirs: every one has then read what it needs before any has written. Each then waits a
    moment before it commits, so that the others write meanwhile unless a lock stops them.

    `pause_between_writes` lets the threads take several locks in turn: a deadlock shows.
    `leads` says whether the calling thread writes first: the others then start their first
    write while its transaction is open. `decides` tells which of the leader's statements settles
    who is first, when its first lock is on something that the others don't need."""
    together = threading.Barrier(threads, timeout=5)
    met = threading.local()
    leader_wrote = threading.Event()

    def at_a_write(_conn: object, _cursor: object, statement: str, *_: object) -> None:
        writes = statement.startswith(("INSERT", "UPDATE", "DELETE")) or statement.endswith(
            ("FOR UPDATE", "FOR NO KEY UPDATE")
        )
        if writes and not getattr(met, "yes", False):
            met.yes = True
            together.wait()
            if leads is not None and not leads():
                assert leader_wrote.wait(timeout=5), "the leading thread wrote nothing"
        elif writes:
            time.sleep(pause_between_writes)

    def after_a_write(_conn: object, _cursor: object, statement: str, *_: object) -> None:
        if getattr(met, "yes", False) and leads is not None and leads() and decides(statement):
            leader_wrote.set()

    def at_a_commit(_conn: object) -> None:
        if getattr(met, "yes", False):
            time.sleep(0.2)

    event.listen(engine, "before_cursor_execute", at_a_write)
    event.listen(engine, "after_cursor_execute", after_a_write)
    event.listen(engine, "commit", at_a_commit)
    try:
        yield
    finally:
        event.remove(engine, "commit", at_a_commit)
        event.remove(engine, "after_cursor_execute", after_a_write)
        event.remove(engine, "before_cursor_execute", at_a_write)
