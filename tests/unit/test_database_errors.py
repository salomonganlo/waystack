"""What a database error says in a log or a traceback: never what someone typed or who they are."""

import re
import traceback
from collections.abc import Iterator

import pytest
from sqlalchemy import Engine, insert, text
from sqlalchemy.exc import DBAPIError, PendingRollbackError
from sqlmodel import Session

from app.config import PROJECT_ROOT
from app.db import create_db_engine
from app.models import Account, Developer
from app.web import get_now
from tests.databases import needs_postgres

PRIVATE = "ada-private"
EMAIL = f"{PRIVATE}@example.com"


@pytest.fixture
def engine(database_url: str) -> Iterator[Engine]:
    engine = create_db_engine(database_url, 5)
    yield engine
    engine.dispose()


def shown(error: BaseException) -> str:
    """All that a log can hold of the error: its text and its traceback, causes included."""
    return "\n".join([str(error), repr(error), *traceback.format_exception(error)])


def account(developer_id: int) -> Account:
    now = get_now()
    return Account(
        developer_id=developer_id,
        issuer="https://auth.example.com/oidc",
        subject=PRIVATE,
        email=EMAIL,
        email_verified_at=now,
        created_at=now,
        last_sign_in_at=now,
        last_active_at=now,
    )


def test_a_value_that_is_already_there(engine: Engine) -> None:
    with Session(engine) as session:
        session.add(Developer(display_name="Ada", email=EMAIL))
        session.commit()
        session.add(Developer(display_name="Ada", email=EMAIL))
        with pytest.raises(DBAPIError) as refused:
            session.commit()
        with pytest.raises(PendingRollbackError) as later:  # it quotes the first error
            session.commit()

    assert "unique constraint" in str(refused.value).lower()  # still says what went wrong
    assert PRIVATE not in shown(refused.value)
    assert PRIVATE not in shown(later.value)


def test_a_second_account_of_one_person(engine: Engine) -> None:
    with Session(engine) as session:
        developers = [Developer(display_name="Ada"), Developer(display_name="Ada")]
        session.add_all(developers)
        session.flush()
        for developer in developers:
            assert developer.id is not None
            session.add(account(developer.id))
        with pytest.raises(DBAPIError) as refused:
            session.commit()

    assert PRIVATE not in shown(refused.value)


def test_a_row_with_a_value_missing(engine: Engine) -> None:
    with engine.connect() as connection, pytest.raises(DBAPIError) as refused:
        connection.execute(insert(Developer).values(display_name=None, email=EMAIL))

    assert "display_name" in str(refused.value)
    assert PRIVATE not in shown(refused.value)


def test_a_query_that_fails(engine: Engine) -> None:
    query = text("SELECT * FROM no_such_table WHERE goal = :goal")
    with engine.connect() as connection, pytest.raises(DBAPIError) as refused:
        connection.execute(query, {"goal": PRIVATE})

    assert "no_such_table" in str(refused.value)
    assert PRIVATE not in shown(refused.value)


@needs_postgres
def test_a_value_of_the_wrong_kind(engine: Engine) -> None:
    """Postgres quotes it in the first line of its message."""
    with engine.connect() as connection, pytest.raises(DBAPIError) as refused:
        connection.execute(text("SELECT CAST(CAST(:goal AS text) AS integer)"), {"goal": PRIVATE})

    assert "22P02" in str(refused.value)
    assert PRIVATE not in shown(refused.value)


def test_every_engine_of_the_project_is_made_in_one_place() -> None:
    makers = [
        path.relative_to(PROJECT_ROOT).as_posix()
        for folder in ("app", "migrations", "scripts")
        for path in (PROJECT_ROOT / folder).rglob("*.py")
        if re.search(r"\bcreate_engine\(", path.read_text(encoding="utf-8"))
    ]

    assert makers == ["app/db.py"]
