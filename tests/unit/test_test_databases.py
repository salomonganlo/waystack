"""The suite's own databases: only a `waystack_test` one is ever opened on Postgres (#258)."""

import os
import subprocess
import sys
import time

import pytest
from sqlalchemy import URL, Connection, Engine, NullPool, create_engine, event, text

from app.config import PROJECT_ROOT
from tests.databases import SERVER, TestRun, needs_postgres, postgres_test_server

HOST = "postgresql+psycopg://127.0.0.1:1"  # nothing listens there


@pytest.mark.parametrize(
    "name",
    ["waystack_dev", "waystack_agent", "waystack_scratch", "waystack_testing", "waystack", ""],
)
def test_a_database_that_is_not_a_test_one_is_refused(name: str) -> None:
    with pytest.raises(pytest.UsageError, match="waystack_test"):
        postgres_test_server(f"{HOST}/{name}")


@pytest.mark.parametrize("name", ["waystack_test", "waystack_test_ci"])
def test_a_test_database_is_accepted(name: str) -> None:
    url = postgres_test_server(f"{HOST}/{name}")

    assert url is not None
    assert url.database == name


@pytest.mark.parametrize("query", ["dbname=waystack_dev", "host=db.example.com", "sslmode=disable"])
def test_an_address_with_a_query_string_is_refused(query: str) -> None:
    """`?dbname=` wins over the name in the path, and `?host=` over the host."""
    with pytest.raises(pytest.UsageError, match="query"):
        postgres_test_server(f"{HOST}/waystack_test?{query}")


@pytest.mark.parametrize("address", ["db.example.com", "", "127.0.0.1,db.example.com"])
def test_a_server_that_is_not_this_machine_is_refused(address: str) -> None:
    with pytest.raises(pytest.UsageError, match="this machine"):
        postgres_test_server(f"postgresql+psycopg://{address}/waystack_test")


def test_the_suite_refuses_a_bad_address_before_any_test_or_fixture_runs() -> None:
    env = os.environ | {"TEST_DATABASE_URL": f"{HOST}/waystack_test?dbname=waystack_dev"}

    run = subprocess.run(
        [sys.executable, "-m", "pytest", "-q", "tests/unit/test_db.py"],
        cwd=PROJECT_ROOT,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )

    assert run.returncode != 0
    assert "query" in run.stdout + run.stderr
    assert "passed" not in run.stdout


@pytest.fixture(scope="module")
def opened_early() -> str:
    """What a fixture that runs before every test's own fixtures gets from another database."""
    try:
        create_engine(f"{HOST}/waystack_dev").connect()
    except Exception as error:
        return repr(error)
    return "connected"


def test_a_fixture_shared_by_tests_is_guarded_too(opened_early: str) -> None:
    assert "a test opened the Postgres database waystack_dev" in opened_early


def test_without_an_address_the_suite_runs_on_sqlite() -> None:
    assert postgres_test_server("") is None


def test_a_sqlite_address_is_refused() -> None:
    with pytest.raises(pytest.UsageError, match="postgresql"):
        postgres_test_server("sqlite:///waystack_test")


@pytest.mark.parametrize("name", ["waystack_dev", "waystack_agent"])
def test_a_test_that_opens_another_postgres_database_fails_before_connecting(name: str) -> None:
    with pytest.raises(AssertionError, match=name):
        create_engine(f"{HOST}/{name}").connect()


def databases(server: URL) -> set[str]:
    with create_engine(server, poolclass=NullPool).connect() as connection:
        return set(connection.execute(text("SELECT datname FROM pg_database")).scalars())


@needs_postgres
def test_the_databases_of_a_killed_run_are_dropped_by_the_next_and_those_of_a_live_one_kept() -> (
    None
):
    assert SERVER is not None
    keep = """
import time
from tests.databases import SERVER, TestRun
with TestRun.on(SERVER) as run, run.database() as url:
    print(url.database, flush=True)
    time.sleep(60)
"""
    with subprocess.Popen(
        [sys.executable, "-c", keep], cwd=PROJECT_ROOT, stdout=subprocess.PIPE, text=True
    ) as other:
        assert other.stdout is not None
        name = other.stdout.readline().strip()
        with TestRun.on(SERVER):
            assert name in databases(SERVER)
        other.kill()
    for _ in range(50):  # until the server has noticed that the connection is gone
        with TestRun.on(SERVER):
            if name not in databases(SERVER):
                return
        time.sleep(0.1)
    pytest.fail(f"{name} is still there")


@needs_postgres
def test_a_database_is_dropped_while_a_test_left_a_connection_open() -> None:
    assert SERVER is not None
    with TestRun.on(SERVER) as run:
        with run.database() as url:
            left_open = create_engine(url).connect()
        assert url.database not in databases(SERVER)
    left_open.invalidate()


@needs_postgres
def test_a_database_is_dropped_though_a_connection_opens_just_before() -> None:
    """The server waits 5 s for it to go, then refuses the DROP."""
    assert SERVER is not None
    opened: list[Connection] = []

    def connect_first(_connection: object, _cursor: object, statement: str, *_: object) -> None:
        if statement.startswith("DROP DATABASE") and str(url.database) in statement and not opened:
            opened.append(create_engine(url).connect())

    with TestRun.on(SERVER) as run:
        event.listen(Engine, "before_cursor_execute", connect_first)
        try:
            with run.database() as url:
                pass
        finally:
            event.remove(Engine, "before_cursor_execute", connect_first)
        assert opened
        assert url.database not in databases(SERVER)
    opened[0].invalidate()
