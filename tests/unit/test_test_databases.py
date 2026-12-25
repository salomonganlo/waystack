"""The suite's own databases: only a `waystack_test` one is ever opened on Postgres (#258)."""

import pytest
from sqlalchemy import create_engine

from tests.databases import postgres_test_server

HOST = "postgresql+psycopg://offline.invalid"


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


def test_without_an_address_the_suite_runs_on_sqlite() -> None:
    assert postgres_test_server("") is None


def test_a_sqlite_address_is_refused() -> None:
    with pytest.raises(pytest.UsageError, match="postgresql"):
        postgres_test_server("sqlite:///waystack_test")


@pytest.mark.parametrize("name", ["waystack_dev", "waystack_agent"])
def test_a_test_that_opens_another_postgres_database_fails_before_connecting(name: str) -> None:
    with pytest.raises(AssertionError, match=name):
        create_engine(f"{HOST}/{name}").connect()
