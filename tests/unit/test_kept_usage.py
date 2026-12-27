"""Signing up again after a deletion gives no new AI allowance (#262, D61), and what is kept for
that goes when the month ends. The races run on Postgres only."""

import asyncio
import hashlib
import itertools
import json
import logging
import random
import re
import threading
from collections import Counter
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import suppress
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
from app.accounts import AccountDeleted, Person, sign_in, signed_in
from app.auth.logto import LogtoUsers
from app.budget_warnings import WarningMeter
from app.config import PROJECT_ROOT
from app.data_export import export_data
from app.db import create_db_engine
from app.domain.budget import TOO_MANY_REQUESTS, Budget, Period
from app.domain.skill_graph import load_skill_graph
from app.error_reporting import init_error_reporting
from app.kept_usage import Fingerprints, forget_ended_months
from app.ledger import Ledger, LedgerMeter, spending_report
from app.llm.asking import AIRequest, ask_for
from app.llm.failures import CallRefused
from app.llm.paid_calls import Outcome, PaidCall, metered
from app.models import Account, Developer, LedgerEntry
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


def counted(engine: Engine, developer_id: int) -> int:
    """The cents that count for the developer's allowance of this month: a percent each."""
    ledger = Ledger(engine, Budget(developer_month=100 * CENT), clock=lambda: NOW)
    with Session(engine) as session:
        (month,) = ledger.allowance_use(session, developer_id)
    return month.percent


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
    assert counted(engine, again) == 4
    assert owners(engine) == [None, None]  # not theirs: no page and no download shows them
    with pytest.raises(CallRefused):
        call(engine, again, budget=budget)
    call(engine, enter(engine, BO), budget=budget)  # nobody else pays for it


def test_a_call_that_ends_after_the_deletion_is_settled_as_ever(engine: Engine) -> None:
    ada = enter(engine)
    running = call(engine, ada, cost=None)
    delete(engine, ada)

    assert Ledger(engine).settle(running, Outcome.ANSWERED, CENT)

    (entry,) = calls(engine)
    assert (entry.developer_id, entry.cost) == (None, CENT)
    assert counted(engine, enter(engine, AGAIN)) == 1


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
    assert counted(engine, again) == 3


def test_only_this_months_calls_keep_a_fingerprint(engine: Engine) -> None:
    ada = enter(engine)
    call(engine, ada, datetime(2026, 11, 30, 23, 59, tzinfo=UTC))
    delete(engine, ada)
    assert fingerprints(engine) == {None}  # no AI this month: nothing is kept

    ada = enter(engine, AGAIN)
    call(engine, ada, datetime(2026, 12, 1, tzinfo=UTC))
    delete(engine, ada)
    assert fingerprints(engine) == {None, FINGERPRINTS.of("ada@example.com")}


def test_another_email_has_nothing_to_do_with_it_and_local_mode_keeps_nothing(
    engine: Engine,
) -> None:
    ada = enter(engine)
    call(engine, ada)
    delete(engine, ada, fingerprints=None)
    assert (owners(engine), fingerprints(engine)) == ([None], {None})
    assert counted(engine, enter(engine, AGAIN)) == 0

    bo = enter(engine, BO)
    call(engine, bo)
    delete(engine, bo)
    assert counted(engine, enter(engine, replace(BO, subject="cy", email="cy@example.com"))) == 0


@pytest.mark.parametrize("email", ["ada@example.com", "Ada@example.com"])
def test_two_accounts_with_one_address_share_its_allowance(engine: Engine, email: str) -> None:
    """Someone changed their address at the sign-in service and has not signed in since, and the
    old one has a second account."""
    ada = enter(engine)
    call(engine, ada)
    again = enter(engine, replace(AGAIN, email=email))
    call(engine, again)

    assert (counted(engine, ada), counted(engine, again)) == (2, 2)
    delete(engine, ada)
    assert counted(engine, again) == 2
    with Session(engine) as session:  # accounts store it as they did
        assert session.exec(select(Account.email)).all() == [email]


def test_what_an_account_used_with_another_address_does_not_count_for_this_one(
    engine: Engine,
) -> None:
    """Ada used Z, then X, and has lost X at the sign-in service to someone new."""
    ada = enter(engine, person(1, Z))
    call(engine, ada, cost=2 * CENT)
    call(engine, ada, cost=2 * CENT)
    enter(engine, person(1, X))
    call(engine, ada)

    assert counted(engine, enter(engine, person(2, X))) == 1
    assert counted(engine, ada) == 5


def test_the_fingerprint_needs_the_key_and_is_not_shown(engine: Engine) -> None:
    made = FINGERPRINTS.of("ada@example.com")
    assert made != hashlib.sha256(b"ada@example.com").hexdigest()
    assert made != Fingerprints.from_secret("test-other").of("ada@example.com")
    assert len(made) == 64

    ada = enter(engine)
    call(engine, ada)
    with Session(engine) as session:
        account = session.get_one(Account, ada)
        assert account.email_fingerprint == made
        assert made not in repr(account)
    delete(engine, ada)
    (entry,) = calls(engine)
    assert entry.email_fingerprint == made
    assert made not in repr(entry)
    assert "key" not in repr(FINGERPRINTS)


def test_with_a_changed_secret_the_calls_are_found_no_more(engine: Engine) -> None:
    ada = enter(engine)
    call(engine, ada)
    delete(engine, ada)

    assert counted(engine, enter(engine, AGAIN)) == 1
    again = enter(engine, AGAIN, fingerprints=Fingerprints.from_secret("test-other"))
    assert counted(engine, again) == 0


# --- With several addresses ------------------------------------------------------------------

TWO_CALLS = Budget(developer_month=4 * CENT)  # each of them costs 2 cents


def ask_until_refused(engine: Engine, developer_id: int, at: datetime = NOW) -> int:
    """The number of calls the developer still gets."""
    for made in itertools.count():
        try:
            call(engine, developer_id, at, TWO_CALLS, cost=2 * CENT)
        except CallRefused:
            return made
    raise AssertionError


def person(number: int, email: str) -> Person:
    return replace(ADA, subject=f"person-{number}", email=email)


X, Z = "x@example.com", "z@example.com"


def test_changing_the_email_before_the_deletion_gives_no_new_allowance(engine: Engine) -> None:
    allowed: list[int] = []
    for number in range(5):
        developer_id = enter(engine, person(number, X))
        allowed.append(ask_until_refused(engine, developer_id))
        assert enter(engine, person(number, Z)) == developer_id
        delete(engine, developer_id)

    assert allowed == [2, 0, 0, 0, 0]


def test_a_living_account_keeps_no_address_free(engine: Engine) -> None:
    """The use of an address counts for its next holder also while the account that made it
    lives on with another address: else each account in turn could hide it."""
    first = enter(engine, person(1, X))
    allowed = [ask_until_refused(engine, first)]
    enter(engine, person(1, Z))
    second = enter(engine, person(2, X))
    allowed.append(ask_until_refused(engine, second))
    delete(engine, first)
    third = enter(engine, person(3, Z))
    allowed.append(ask_until_refused(engine, third))
    delete(engine, second)
    enter(engine, person(3, X))
    allowed.append(ask_until_refused(engine, enter(engine, person(4, Z))))

    assert sum(allowed) <= 4  # two addresses, two allowances


@pytest.mark.parametrize("seed", range(12))
def test_no_order_of_changes_and_deletions_gives_more_than_one_allowance_an_address(
    engine: Engine, seed: int
) -> None:
    """Someone with three addresses tries everything; the sign-in service lets one of its users
    at a time have an address. Not every change is followed by a sign-in."""
    chance = random.Random(seed)
    addresses = [X, Z, "y@example.com"]
    at_the_service: dict[int, str] = {}  # each living person's address there
    developers: dict[int, int] = {}
    made: Counter[str] = Counter()  # by the address that Waystack knew
    known: dict[int, str] = {}
    for number in range(80):
        free = [address for address in addresses if address not in at_the_service.values()]
        who = chance.choice([*at_the_service, None])
        action = chance.choice(["change", "enter", "use", "use", "delete"])
        if who is None or action in ("change", "enter"):
            if who is None:
                who = number
            if who not in at_the_service or action == "change":
                if not free:
                    continue
                at_the_service[who] = chance.choice(free)
            if action == "enter" or who not in developers:
                spelling = chance.choice([str, str.upper])(at_the_service[who])
                developers[who] = enter(engine, person(who, spelling))
                known[who] = at_the_service[who]
        elif action == "use":
            made[known[who]] += ask_until_refused(engine, developers[who])
        else:
            delete(engine, developers.pop(who))
            del at_the_service[who]

    assert made.total() > 0
    assert all(count <= 2 for count in made.values()), made


def test_a_call_under_way_stays_with_the_address_it_was_made_with(engine: Engine) -> None:
    ada = enter(engine, person(1, X))
    running = call(engine, ada, budget=TWO_CALLS, cost=None)
    enter(engine, person(1, Z))
    delete(engine, ada)

    assert Ledger(engine).settle(running, Outcome.ANSWERED, 2 * CENT)
    assert ask_until_refused(engine, enter(engine, person(2, X))) == 1


def test_the_calls_of_a_changed_email_stay_the_living_developers(engine: Engine) -> None:
    """In their allowance and in their download; and the fingerprint goes with the month."""
    ada = enter(engine, person(1, X))
    assert ask_until_refused(engine, ada) == 2
    enter(engine, person(1, Z))
    next_holder = enter(engine, person(2, X))

    graph = load_skill_graph(PROJECT_ROOT / "skills.json")
    with Session(engine) as session:
        for developer_id, exported in ((ada, 2), (next_holder, 0)):
            developer = session.get_one(Developer, developer_id)
            export = export_data(session, graph, developer, now=NOW)
            assert len(export.ai_usage) == exported
            assert FINGERPRINTS.of(X) not in export.model_dump_json()
            assert FINGERPRINTS.of(Z) not in export.model_dump_json()
    assert owners(engine) == [ada, ada]
    assert ask_until_refused(engine, ada) == 0
    assert fingerprints(engine) == {FINGERPRINTS.of(X)}
    january = datetime(2027, 1, 1, tzinfo=UTC)
    with Session(engine) as session:
        forget_ended_months(session, now=january)
    assert fingerprints(engine) == {None}
    assert owners(engine) == [ada, ada]
    assert ask_until_refused(engine, enter(engine, person(3, X), january), january) == 2


def test_other_letters_are_no_other_email(engine: Engine) -> None:
    ada = enter(engine, person(1, X))
    ask_until_refused(engine, ada)

    enter(engine, person(1, "X@Example.com"))

    assert fingerprints(engine) == {None}  # nothing to note
    delete(engine, ada)
    assert ask_until_refused(engine, enter(engine, person(2, X))) == 0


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

    january = datetime(2027, 1, 1, tzinfo=UTC)  # before the app has looked
    again = enter(engine, AGAIN, january)

    ledger = Ledger(engine, Budget(developer_month=CENT), clock=lambda: january)
    with Session(engine) as session:
        assert [use.percent for use in ledger.allowance_use(session, again)] == [0]


# --- At the same time ------------------------------------------------------------------------


@needs_postgres
def test_a_deletion_and_a_sign_up_at_once_lose_no_call(engine: Engine) -> None:
    ada = enter(engine)
    for _ in range(3):
        call(engine, ada)

    with first_writes_together(engine, pause_between_writes=0.02), ThreadPoolExecutor(2) as threads:
        deleted, entered = threads.submit(delete, engine, ada), threads.submit(enter, engine, AGAIN)
        deleted.result(timeout=30)
        again = entered.result(timeout=30)

    assert counted(engine, again) == 3


@needs_postgres
def test_a_call_that_begins_during_the_deletion_counts_or_is_refused(engine: Engine) -> None:
    ada = enter(engine)
    call(engine, ada, cost=2 * CENT)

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

    assert counted(engine, enter(engine, AGAIN)) == (4 if made else 2)


@needs_postgres
@pytest.mark.parametrize("change_leads", [True, False])
def test_a_call_that_begins_during_a_change_of_the_email_counts_for_the_right_one(
    engine: Engine, change_leads: bool
) -> None:
    """Written before the change, it is the old address's; after it, the new one's."""
    ada = enter(engine, person(1, X))
    call(engine, ada, cost=2 * CENT)
    this_thread = threading.local()

    def changing() -> None:
        this_thread.changes = True
        enter(engine, person(1, Z))

    def calling() -> None:
        this_thread.changes = False
        call(engine, ada, cost=2 * CENT)

    with (
        first_writes_together(
            engine,
            leads=lambda: this_thread.changes is change_leads,
            # The change locks the account first, but a call only waits for the developer.
            decides=lambda statement: (
                "FROM developer" in statement or "INTO paid_call" in statement
            ),
        ),
        ThreadPoolExecutor(2) as threads,
    ):
        for request in [threads.submit(changing), threads.submit(calling)]:
            request.result(timeout=30)

    assert counted(engine, ada) == 4
    assert counted(engine, enter(engine, person(2, X))) == (2 if change_leads else 4)


@needs_postgres
def test_two_accounts_that_swap_their_addresses_do_not_wait_for_each_other(
    engine: Engine,
) -> None:
    one, two = enter(engine, person(1, X)), enter(engine, person(2, Z))
    call(engine, one)
    call(engine, two, cost=2 * CENT)

    with (
        first_writes_together(engine, 3, pause_between_writes=0.02),
        ThreadPoolExecutor(3) as threads,
    ):
        for request in [
            threads.submit(enter, engine, person(1, Z)),
            threads.submit(enter, engine, person(2, X)),
            threads.submit(delete, engine, two),
        ]:
            with suppress(AccountDeleted, AssertionError):  # the second one, if deleted first
                request.result(timeout=30)

    assert counted(engine, one) == 3
    assert counted(engine, enter(engine, person(3, X))) == 1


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

    again = enter(engine, AGAIN)
    with pytest.raises(SQLAlchemyError) as failed:
        counted(engine, again)
    logging.getLogger("app").error("A request failed", exc_info=failed.value)
    sentry_sdk.capture_exception(failed.value)
    sentry_sdk.flush()

    (event,) = sentry_transport.events
    assert "exception" in event
    for private in (kept, "ada@example.com"):
        assert private not in caplog.text
        assert private not in json.dumps(event)


def test_the_report_leaves_deleted_accounts_out_of_the_most_one_developer_spent(
    engine: Engine,
) -> None:
    """A fingerprint serves the allowance only: the owner's report does not group by it."""
    ada = enter(engine)
    for cents in (3, 4):
        call(engine, ada, cost=cents * CENT)
    delete(engine, ada)
    call(engine, enter(engine, BO), cost=2 * CENT)
    ledger = Ledger(engine, Budget(developer_day=20 * CENT), clock=lambda: NOW)

    today = spending_report(ledger, Period.DAY)

    most = "most by 1 developer (without deleted accounts) 0.0200 USD  of 0.20 USD (10%)"
    assert most in today
    assert re.search(r"total +0.0900 USD", today)
