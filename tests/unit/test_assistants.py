"""Two requests about one assistant at once (#303). SQLite runs one writer at a time; the order
that matters shows on Postgres (`make test-postgres`)."""

from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import Engine
from sqlmodel import Session, select

from app.account_deletion import delete_developer
from app.accounts import Person, sign_in
from app.assistants import Caller, admit, connected_assistants, remove_assistant
from app.db import create_db_engine
from app.kept_usage import Fingerprints
from app.models import Account, AssistantApproval
from tests.databases import first_writes_together, needs_postgres

NOW = datetime(2026, 12, 27, 12, tzinfo=UTC)
FINGERPRINTS = Fingerprints.from_secret("test-key")
ADA = Person(
    issuer="https://auth.example.com/oidc",
    subject="ada",
    email="ada@example.com",
    email_verified=True,
    name="Ada Example",
)
CALLER = Caller(
    issuer=ADA.issuer,
    subject=ADA.subject,
    client_id="https://assistant.example.com/client.json",
    grant_id="grant-1",
    issued_at=NOW - timedelta(minutes=1),
    is_first=True,
)


@pytest.fixture
def engine(database_url: str) -> Iterator[Engine]:
    engine = create_db_engine(database_url, busy_timeout_seconds=10)
    yield engine
    engine.dispose()


@pytest.fixture
def ada(engine: Engine) -> int:
    with Session(engine) as session:
        sign_in(session, ADA, FINGERPRINTS, now=NOW)
        return session.exec(select(Account.developer_id)).one()


def call(engine: Engine, caller: Caller = CALLER) -> bool:
    with Session(engine) as session:
        return admit(session, caller, now=NOW)


def approvals(engine: Engine) -> list[AssistantApproval]:
    with Session(engine) as session:
        return list(session.exec(select(AssistantApproval)).all())


def remove(engine: Engine, developer_id: int) -> None:
    with Session(engine) as session:
        (assistant,) = connected_assistants(session, developer_id)
        assert remove_assistant(session, developer_id, assistant.id, now=NOW)


def together(engine: Engine, *requests: Callable[[], object]) -> list[object]:
    """Each request in a thread of its own, all at their first write at once."""
    with first_writes_together(engine, len(requests)), ThreadPoolExecutor(len(requests)) as pool:
        return [done.result(timeout=30) for done in [pool.submit(each) for each in requests]]


@needs_postgres
def test_two_first_calls_at_once_are_one_approval(engine: Engine, ada: int) -> None:
    assert together(engine, *[lambda: call(engine)] * 3) == [True] * 3

    (approval,) = approvals(engine)
    assert (approval.developer_id, approval.grant_id) == (ada, "grant-1")


@needs_postgres
def test_a_first_call_during_a_removal_leaves_no_access(engine: Engine, ada: int) -> None:
    """Another approval of the assistant, whichever of the two is first."""
    call(engine)
    second = replace(CALLER, grant_id="grant-2")

    together(engine, lambda: remove(engine, ada), lambda: call(engine, second))

    with Session(engine) as session:
        assert connected_assistants(session, ada) == []
    assert not call(engine)
    assert not call(engine, replace(second, issued_at=NOW + timedelta(hours=1)))


@needs_postgres
def test_a_first_call_during_a_deletion_leaves_nothing(engine: Engine, ada: int) -> None:
    def delete() -> None:
        with Session(engine) as session:
            delete_developer(session, ada, FINGERPRINTS, now=NOW)

    together(engine, delete, lambda: call(engine))

    assert approvals(engine) == []


def test_two_developers_may_have_the_same_approval_id(engine: Engine, ada: int) -> None:
    """IDs of the sign-in service are unique there, and nothing here depends on it."""
    with Session(engine) as session:
        sign_in(session, replace(ADA, subject="bo"), FINGERPRINTS, now=NOW)
    of_bo = replace(CALLER, subject="bo")
    assert call(engine) and call(engine, of_bo)

    remove(engine, ada)

    assert not call(engine)
    assert call(engine, of_bo)
