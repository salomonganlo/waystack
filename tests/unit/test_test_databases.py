"""The suite's own databases: only a `waystack_test` one is ever opened on Postgres (#258)."""

import os
import subprocess
import sys

import pytest
from sqlalchemy import create_engine

from app.config import PROJECT_ROOT
from tests.databases import postgres_test_server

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
