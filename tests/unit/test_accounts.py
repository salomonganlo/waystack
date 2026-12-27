"""Accounts and web sessions in the database (#260). The races run on Postgres only: SQLite has
one writer at a time (`make test-postgres`)."""

import hashlib
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import Engine
from sqlmodel import Session, create_engine, select

from app.accounts import (
    IDLE_LIFETIME,
    LONGEST_LIFETIME,
    Person,
    TemporaryEmail,
    connected_developer,
    sign_in,
    sign_out,
    signed_in,
)
from app.db import connect_args, migrate_to_head
from app.domain import gap
from app.kept_usage import Fingerprints
from app.models import Account, CustomSkill, Developer, WebSession
from tests.databases import first_writes_together, needs_postgres

NOW = datetime(2026, 12, 25, 12, tzinfo=UTC)
FINGERPRINTS = Fingerprints.from_secret("test-key")
ADA = Person(
    issuer="https://auth.example.com/oidc",
    subject="ada",
    email="ada@example.com",
    email_verified=True,
    name="Ada Example",
)


@pytest.fixture
def engine(database_url: str) -> Iterator[Engine]:
    engine = create_engine(database_url, connect_args=connect_args(database_url, 10))
    migrate_to_head(engine)
    yield engine
    engine.dispose()


def enter(engine: Engine, person: Person = ADA, now: datetime = NOW) -> str:
    with Session(engine) as session:
        return sign_in(session, person, FINGERPRINTS, now=now)


def developer_id(engine: Engine, raw: str, now: datetime = NOW) -> int | None:
    with Session(engine) as session:
        found = signed_in(session, raw, now=now)
        return found.developer.id if found and found.opens_everything else None


def rows[T](engine: Engine, table: type[T]) -> list[T]:
    with Session(engine) as session:
        return list(session.exec(select(table)).all())


def test_only_the_hash_of_the_session_is_stored(engine: Engine) -> None:
    raw = enter(engine)

    (stored,) = rows(engine, WebSession)
    assert stored.token_hash == hashlib.sha256(raw.encode()).hexdigest()
    assert developer_id(engine, raw) == stored.developer_id
    assert developer_id(engine, stored.token_hash) is None  # a copied row opens nothing
    assert developer_id(engine, "") is None
    assert len(raw) >= 43  # 256 bits
    assert enter(engine) != raw


def test_a_new_developer_has_the_baseline_skill(engine: Engine) -> None:
    enter(engine)

    assert [skill.name for skill in rows(engine, CustomSkill)] == [gap.BASELINE_SKILL_NAME]


def test_the_same_subject_at_another_issuer_is_someone_else(engine: Engine) -> None:
    enter(engine)
    enter(engine, replace(ADA, issuer="https://other.example.com/oidc"))

    assert len(rows(engine, Account)) == len(rows(engine, Developer)) == 2


def test_the_verified_date_is_that_of_the_email(engine: Engine) -> None:
    enter(engine)
    later = NOW + timedelta(days=3)
    enter(engine, now=later)
    (account,) = rows(engine, Account)
    assert (account.email_verified_at, account.last_sign_in_at) == (NOW, later)

    enter(engine, replace(ADA, email="new@example.com"), now=later)
    (account,) = rows(engine, Account)
    assert (account.email, account.email_verified_at) == ("new@example.com", later)


def test_a_domain_listed_later_keeps_nobody_from_their_account(
    engine: Engine, monkeypatch: pytest.MonkeyPatch
) -> None:
    enter(engine)
    monkeypatch.setattr("app.accounts.is_temporary_email", lambda _: True)

    assert developer_id(engine, enter(engine)) is not None
    with pytest.raises(TemporaryEmail):
        enter(engine, replace(ADA, subject="bo"))


def test_a_sign_in_deletes_sessions_that_have_ended_and_no_others(engine: Engine) -> None:
    old = enter(engine)
    recent = enter(engine, replace(ADA, subject="bo"), now=NOW + timedelta(days=1))

    enter(engine, now=NOW + IDLE_LIFETIME)

    hashes = {row.token_hash for row in rows(engine, WebSession)}
    assert len(hashes) == 2
    assert hashlib.sha256(recent.encode()).hexdigest() in hashes
    assert hashlib.sha256(old.encode()).hexdigest() not in hashes


def test_no_use_makes_a_session_live_longer_than_30_days(engine: Engine) -> None:
    raw = enter(engine)
    for day in range(1, 30):
        assert developer_id(engine, raw, NOW + timedelta(days=day)) is not None

    assert developer_id(engine, raw, NOW + LONGEST_LIFETIME) is None


def test_a_signed_out_session_opens_nothing(engine: Engine) -> None:
    raw, other = enter(engine), enter(engine)
    with Session(engine) as session:
        sign_out(session, raw)
        sign_out(session, raw)  # twice is fine

    assert developer_id(engine, raw) is None
    assert developer_id(engine, other) is not None


def test_a_person_is_not_shown_in_logs() -> None:
    assert "ada" not in repr(ADA).lower()


# --- At the same time ------------------------------------------------------------------------


@needs_postgres
def test_two_first_sign_ins_at_once_make_one_account(engine: Engine) -> None:
    with first_writes_together(engine), ThreadPoolExecutor(2) as threads:
        first, second = threads.map(lambda _: enter(engine), range(2))

    (developer,), (account,) = rows(engine, Developer), rows(engine, Account)
    assert developer_id(engine, first) == developer_id(engine, second) == developer.id
    assert account.developer_id == developer.id
    assert len(rows(engine, CustomSkill)) == 1  # nothing is left of the slower one's developer
    assert len(rows(engine, WebSession)) == 2


@needs_postgres
def test_a_sign_in_and_a_request_of_the_session_it_ends_do_not_block_each_other(
    engine: Engine,
) -> None:
    """Both change the account and the session: in one order, so neither waits for ever."""
    raw = enter(engine)
    later = NOW + timedelta(days=2)

    def again() -> str:
        with Session(engine) as session:
            return sign_in(session, ADA, FINGERPRINTS, now=later, previous=raw)

    with (
        first_writes_together(engine, pause_between_writes=0.1),
        ThreadPoolExecutor(2) as threads,
    ):
        signing_in = threads.submit(again)
        requesting = threads.submit(developer_id, engine, raw, later)
        assert signing_in.result(timeout=20)
        requesting.result(timeout=20)

    assert len(rows(engine, WebSession)) == 1


@needs_postgres
def test_two_sign_ins_delete_the_same_ended_sessions_at_once(engine: Engine) -> None:
    people = [replace(ADA, subject=f"person-{number}") for number in range(5)]
    for person in people:
        enter(engine, person)

    with (
        first_writes_together(engine, pause_between_writes=0.05),
        ThreadPoolExecutor(2) as threads,
    ):
        list(threads.map(lambda p: enter(engine, p, NOW + LONGEST_LIFETIME), people[:2]))

    assert len(rows(engine, WebSession)) == 2


def assistant_of(engine: Engine, subject: str = "ada", now: datetime = NOW) -> int | None:
    with Session(engine) as session:
        developer = connected_developer(session, ADA.issuer, subject, now=now)
        return developer.id if developer else None


def test_an_assistant_acts_for_the_account_of_its_token(engine: Engine) -> None:
    raw = enter(engine)

    assert assistant_of(engine) == developer_id(engine, raw)
    assert assistant_of(engine, "bo") is None
    with Session(engine) as session:
        assert connected_developer(session, "https://other.example.com", "ada", now=NOW) is None


def test_the_use_of_an_assistant_counts_as_activity(engine: Engine) -> None:
    enter(engine)

    assistant_of(engine, now=NOW + timedelta(hours=23))  # few calls write
    assert rows(engine, Account)[0].last_active_at == NOW
    later = NOW + timedelta(days=40)  # no web session lives as long
    assert assistant_of(engine, now=later) is not None
    assert rows(engine, Account)[0].last_active_at == later


def test_an_account_whose_email_is_refused_opens_no_assistant(engine: Engine) -> None:
    enter(engine)
    raw = enter(engine, replace(ADA, email_verified=False))
    assert assistant_of(engine) is None

    with Session(engine) as session:
        sign_out(session, raw)  # the refusal is the account's, and outlives the session
    assert assistant_of(engine) is None

    enter(engine)
    assert assistant_of(engine) is not None
