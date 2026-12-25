"""Signing up again after a deletion gives no new AI allowance (#262, D61), and what is kept for
that goes when the month ends. The races run on Postgres only."""

import asyncio
import hashlib
import json
import logging
import threading
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import cast

import pytest
import sentry_sdk
from pydantic import SecretStr
from sqlalchemy import Engine, text
from sqlalchemy.exc import SQLAlchemyError
from sqlmodel import Session, select

from app.account_deletion import SignInRemovals, delete_developer
from app.accounts import Person, sign_in, signed_in
from app.auth.logto import LogtoUsers
from app.budget_warnings import WarningMeter
from app.db import create_db_engine
from app.domain.budget import TOO_MANY_REQUESTS, Budget, Period
from app.error_reporting import init_error_reporting
from app.kept_usage import Fingerprints
from app.ledger import Ledger, LedgerMeter, spending_report
from app.llm.asking import AIRequest, ask_for
from app.llm.failures import CallRefused
from app.llm.paid_calls import Outcome, PaidCall, metered
from app.models import Account, LedgerEntry
from tests.conftest import FakeSentryTransport, isolated_settings
from tests.databases import first_writes_together, needs_postgres
from tests.unit.test_account_deletion import FakeUsers
from tests.unit.test_error_reporting import FAKE_DSN

NOW = datetime(2026, 12, 25, 12, tzinfo=UTC)
CENT = Decimal("0.01")
FINGERPRINTS = Fingerprints.from_secret("test-key")
ADA = Person("https://auth.example.com/oidc", "ada", "ada@example.com", True, "Ada Example")
AGAIN = replace(ADA, subject="ada-again")
BO = replace(ADA, subject="bo", email="bo@example.com")


@pytest.fixture
def engine(database_url: str) -> Iterator[Engine]:
    engine = create_db_engine(database_url, busy_timeout_seconds=10)
    yield engine
    engine.dispose()


def enter(
    engine: Engine,
    person: Person = ADA,
    now: datetime = NOW,
    fingerprints: Fingerprints = FINGERPRINTS,
) -> int:
    with Session(engine) as session:
        raw = sign_in(session, person, fingerprints, now=now)
        found = signed_in(session, raw, now=now)
        assert found is not None and found.developer.id is not None
        return found.developer.id


def delete(
    engine: Engine,
    developer_id: int,
    now: datetime = NOW,
    fingerprints: Fingerprints | None = FINGERPRINTS,
) -> None:
    with Session(engine) as session:
        delete_developer(session, developer_id, fingerprints, now=now)


def call(
    engine: Engine,
    developer_id: int,
    at: datetime = NOW,
    budget: Budget | None = None,
    cost: Decimal | None = CENT,
) -> PaidCall:
    """One paid request of the developer; still running when `cost` is None."""
    ledger = Ledger(engine, budget or Budget(), clock=lambda: at)
    made = PaidCall(kind="review", provider="test", model="test-model", most=2 * CENT)
    ledger.reserve(made, AIRequest(developer_id))
    if cost is not None:
        ledger.settle(made, Outcome.ANSWERED, cost)
    return made


def calls(engine: Engine) -> list[LedgerEntry]:
    with Session(engine) as session:
        return list(session.exec(select(LedgerEntry)))


def owners(engine: Engine) -> list[int | None]:
    return [entry.developer_id for entry in calls(engine)]


def fingerprints(engine: Engine) -> set[str | None]:
    return {entry.email_fingerprint for entry in calls(engine)}


def total(engine: Engine) -> Decimal:
    ledger = Ledger(engine, clock=lambda: NOW)
    return sum((row.spent for row in ledger.spending(Period.YEAR)), Decimal(0))


@pytest.mark.parametrize("limit", ["developer_day", "developer_month"])
def test_the_allowance_goes_on_where_it_was(engine: Engine, limit: str) -> None:
    budget = replace(Budget(), **{limit: 5 * CENT})
    ada = enter(engine)
    call(engine, ada, cost=2 * CENT)
    call(engine, ada, cost=None)  # still running: it counts with the most it can cost
    before = total(engine)
    delete(engine, ada)
    assert total(engine) == before

    again = enter(engine, AGAIN)

    assert total(engine) == before
    assert owners(engine) == [again, again]
    assert fingerprints(engine) == {None}
    with pytest.raises(CallRefused):
        call(engine, again, budget=budget)
    call(engine, enter(engine, BO), budget=budget)  # nobody else pays for it


def test_a_call_that_ends_after_the_deletion_is_settled_as_ever(engine: Engine) -> None:
    ada = enter(engine)
    running = call(engine, ada, cost=None)
    delete(engine, ada)

    assert Ledger(engine).settle(running, Outcome.ANSWERED, CENT)

    again = enter(engine, AGAIN)
    (entry,) = calls(engine)
    assert (entry.developer_id, entry.cost) == (again, CENT)


def test_the_limit_of_a_minute_is_not_escaped(engine: Engine) -> None:
    budget = Budget(developer_day=100 * CENT)
    ada = enter(engine)
    for _ in range(10):
        call(engine, ada, budget=budget)
    delete(engine, ada)

    with pytest.raises(CallRefused, match=TOO_MANY_REQUESTS):
        call(engine, enter(engine, AGAIN), NOW + timedelta(seconds=30), budget)


def test_deleting_again_and_again_changes_nothing(engine: Engine) -> None:
    for number in range(3):
        developer_id = enter(engine, replace(ADA, subject=f"ada-{number}"))
        call(engine, developer_id)
        delete(engine, developer_id)

    assert owners(engine) == [None] * 3
    again = enter(engine, replace(AGAIN, email="ADA@Example.com"))  # capital letters
    assert owners(engine) == [again] * 3


def test_only_this_months_calls_keep_a_fingerprint(engine: Engine) -> None:
    ada = enter(engine)
    call(engine, ada, datetime(2026, 11, 30, 23, 59, tzinfo=UTC))
    delete(engine, ada)
    assert fingerprints(engine) == {None}  # no AI this month: nothing is kept

    ada = enter(engine, AGAIN)
    call(engine, ada, datetime(2026, 12, 1, tzinfo=UTC))
    delete(engine, ada)
    assert fingerprints(engine) == {None, FINGERPRINTS.of("ada@example.com")}


def test_another_email_and_local_mode_get_and_keep_nothing(engine: Engine) -> None:
    ada = enter(engine)
    call(engine, ada)
    delete(engine, ada)
    enter(engine, BO)
    assert owners(engine) == [None]

    again = enter(engine, AGAIN)
    delete(engine, again, fingerprints=None)
    assert (owners(engine), fingerprints(engine)) == ([None], {None})


def test_an_account_that_has_the_email_already_gets_the_calls(engine: Engine) -> None:
    """Someone changed their address at the sign-in service and used the old one for a second
    account, before they deleted the first."""
    ada = enter(engine)
    call(engine, ada)
    again = enter(engine, AGAIN)

    delete(engine, ada)

    assert (owners(engine), fingerprints(engine)) == ([again], {None})


def test_an_account_with_the_email_in_other_letters_gets_them_too(engine: Engine) -> None:
    ada = enter(engine)
    call(engine, ada)
    again = enter(engine, replace(AGAIN, email="Ada@example.com"))
    delete(engine, ada)
    assert owners(engine) == [again]
    with Session(engine) as session:  # accounts store it as they did
        assert session.exec(select(Account.email)).all() == ["Ada@example.com"]


def test_the_fingerprint_needs_the_key_and_is_not_shown(engine: Engine) -> None:
    made = FINGERPRINTS.of("ada@example.com")
    assert made != hashlib.sha256(b"ada@example.com").hexdigest()
    assert made != Fingerprints.from_secret("test-other").of("ada@example.com")
    assert len(made) == 64

    ada = enter(engine)
    call(engine, ada)
    delete(engine, ada)
    (entry,) = calls(engine)
    assert entry.email_fingerprint == made
    assert made not in repr(entry)
    assert "key" not in repr(FINGERPRINTS)


def test_with_a_changed_secret_the_calls_are_found_no_more(engine: Engine) -> None:
    ada = enter(engine)
    call(engine, ada)
    delete(engine, ada)

    enter(engine, AGAIN, fingerprints=Fingerprints.from_secret("test-other"))

    assert owners(engine) == [None]


# --- When the month ends ---------------------------------------------------------------------


@dataclass
class Clock:
    now: datetime

    def __call__(self) -> datetime:
        return self.now


def test_the_app_removes_the_fingerprints_when_the_month_ends(
    engine: Engine, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Its background task does, from the first look after a start, and whoever signs up."""
    monkeypatch.setattr("app.account_deletion.LOOK_EVERY_SECONDS", 0.01)
    ada = enter(engine)
    call(engine, ada)
    delete(engine, ada)
    before = total(engine)
    clock = Clock(datetime(2026, 12, 31, 23, 59, 59, tzinfo=UTC))

    async def work() -> None:
        app = SignInRemovals(engine, cast(LogtoUsers, FakeUsers()), clock)
        with pytest.raises(TimeoutError):
            await asyncio.wait_for(app.run(), 0.3)

    asyncio.run(work())
    assert fingerprints(engine) == {FINGERPRINTS.of("ada@example.com")}

    clock.now = datetime(2027, 1, 1, tzinfo=UTC)
    asyncio.run(work())
    assert fingerprints(engine) == {None}
    assert total(engine) == before


def test_a_fingerprint_of_last_month_gives_nothing_back(engine: Engine) -> None:
    ada = enter(engine)
    call(engine, ada)
    delete(engine, ada)

    enter(engine, AGAIN, datetime(2027, 1, 1, tzinfo=UTC))  # before the app has looked

    assert owners(engine) == [None]


# --- At the same time ------------------------------------------------------------------------


@needs_postgres
def test_two_sign_ups_at_once_get_each_call_once(engine: Engine) -> None:
    ada = enter(engine)
    for _ in range(3):
        call(engine, ada)
    delete(engine, ada)

    with first_writes_together(engine), ThreadPoolExecutor(2) as threads:
        first, second = threads.map(
            lambda subject: enter(engine, replace(ADA, subject=subject)), ["one", "two"]
        )

    (owner,) = set(owners(engine))
    assert owner in (first, second)
    assert len(calls(engine)) == 3
    assert fingerprints(engine) == {None}


@needs_postgres
@pytest.mark.parametrize("deletion_leads", [True, False])
def test_a_deletion_and_a_sign_up_at_once_lose_no_call(
    engine: Engine, deletion_leads: bool
) -> None:
    ada = enter(engine)
    for _ in range(3):
        call(engine, ada)
    this_thread = threading.local()

    def deleting() -> None:
        this_thread.deletes = True
        delete(engine, ada)

    def entering() -> int:
        this_thread.deletes = False
        return enter(engine, AGAIN)

    with (
        first_writes_together(
            engine, pause_between_writes=0.02, leads=lambda: this_thread.deletes is deletion_leads
        ),
        ThreadPoolExecutor(2) as threads,
    ):
        deleted, entered = threads.submit(deleting), threads.submit(entering)
        deleted.result(timeout=30)
        again = entered.result(timeout=30)

    assert owners(engine) == [again] * 3
    assert fingerprints(engine) == {None}


@needs_postgres
def test_a_call_that_begins_during_the_deletion_counts_or_is_refused(engine: Engine) -> None:
    ada = enter(engine)
    call(engine, ada)

    def calling() -> bool:
        try:
            call(engine, ada, cost=None)
        except Exception:  # their developer was gone first
            return False
        return True

    with first_writes_together(engine), ThreadPoolExecutor(2) as threads:
        deleted, called = threads.submit(delete, engine, ada), threads.submit(calling)
        deleted.result(timeout=30)
        made = called.result(timeout=30)

    again = enter(engine, AGAIN)
    assert owners(engine) == [again] * (2 if made else 1)


# --- Next to the owner's warnings and report (#261) ---


def test_a_call_that_ends_after_the_deletion_still_warns_the_owner_and_names_nobody(
    engine: Engine, caplog: pytest.LogCaptureFixture, sentry_transport: FakeSentryTransport
) -> None:
    init_error_reporting(isolated_settings(sentry_dsn=SecretStr(FAKE_DSN)))
    ada = enter(engine)
    ledger = Ledger(engine, Budget(site_day=2 * CENT), clock=lambda: NOW)
    meter = WarningMeter(LedgerMeter(ledger), ledger)

    async def ask() -> None:
        ask_for(ada)
        async with metered(meter, PaidCall("review", "test", "test-model", 2 * CENT)) as made:
            delete(engine, ada)
            made.cost = CENT
        await meter.finish()

    asyncio.run(ask())
    sentry_sdk.flush()

    (entry,) = calls(engine)
    assert (entry.developer_id, entry.cost) == (None, CENT)
    (event,) = sentry_transport.events
    assert event["message"] == "The site has used 50% of its AI budget for the day"
    assert event["message"] in caplog.text
    for private in (FINGERPRINTS.of(ADA.email or ""), ADA.email, ADA.name, ADA.issuer):
        assert private
        assert private not in caplog.text
        assert private not in json.dumps(event)


def test_a_failed_statement_reports_no_fingerprint(
    engine: Engine, caplog: pytest.LogCaptureFixture, sentry_transport: FakeSentryTransport
) -> None:
    init_error_reporting(isolated_settings(sentry_dsn=SecretStr(FAKE_DSN)))
    ada = enter(engine)
    call(engine, ada)
    delete(engine, ada)
    (kept,) = fingerprints(engine)
    assert kept
    with engine.begin() as connection:
        connection.execute(text("ALTER TABLE paid_call RENAME TO paid_call_away"))

    with pytest.raises(SQLAlchemyError) as failed:
        enter(engine, AGAIN)
    logging.getLogger("app").error("A request failed", exc_info=failed.value)
    sentry_sdk.capture_exception(failed.value)
    sentry_sdk.flush()

    (event,) = sentry_transport.events
    assert "exception" in event
    for private in (kept, "ada@example.com"):
        assert private not in caplog.text
        assert private not in json.dumps(event)


def test_the_report_counts_a_deleted_developer_as_the_one_they_were(engine: Engine) -> None:
    """Two people deleted their accounts: neither their calls together nor those of nobody are
    'the most by 1 developer'."""
    ada, bo = enter(engine), enter(engine, BO)
    for cents in (3, 4):
        call(engine, ada, cost=cents * CENT)
    call(engine, bo, cost=5 * CENT)
    delete(engine, ada)
    delete(engine, bo)
    call(engine, enter(engine, replace(BO, subject="cy", email="cy@example.com")), cost=2 * CENT)
    ledger = Ledger(engine, Budget(developer_day=20 * CENT), clock=lambda: NOW)
    ledger.reserve(PaidCall("review", "test", "test-model", 15 * CENT), None)  # of nobody

    today = spending_report(ledger, Period.DAY)

    assert "most by 1 developer      0.0700 USD  of 0.20 USD (35%)" in today
    for kept in fingerprints(engine):
        assert kept is None or kept not in today
