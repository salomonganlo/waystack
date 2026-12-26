"""The ledger of paid calls and the budget it keeps (ADR 0005, D58), on SQLite and Postgres."""

import asyncio
import threading
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from uuid import UUID

import pytest
from sqlalchemy import Engine, delete, func, text
from sqlalchemy.exc import OperationalError
from sqlmodel import Session, col, create_engine, select

from app.db import connect_args, migrate_to_head
from app.domain.budget import TOO_MANY_REQUESTS, UNCHECKED, UNKNOWN_PRICE, Budget, Period
from app.ledger import LOST_AFTER, RESERVING, Ledger, LedgerMeter, spending_report
from app.llm.asking import AIRequest, ask_for, current_request
from app.llm.failures import CallRefused
from app.llm.paid_calls import Outcome, PaidCall, metered
from app.models import CallStatus, Developer, LedgerEntry
from tests.databases import needs_postgres

NOON = datetime(2026, 12, 25, 12, tzinfo=UTC)
CENT = Decimal("0.01")


@dataclass
class Clock:
    now: datetime = NOON

    def __call__(self) -> datetime:
        return self.now


@pytest.fixture
def engine(database_url: str) -> Iterator[Engine]:
    """A migrated database with developers 1 and 2."""
    engine = create_engine(database_url, connect_args=connect_args(database_url, 10))
    migrate_to_head(engine)
    with Session(engine) as session:
        for name in ("one", "two"):
            session.add(Developer(display_name=name, email=f"{name}@example.com"))
            session.commit()
    yield engine
    engine.dispose()


@pytest.fixture
def clock() -> Clock:
    return Clock()


def paid(most: Decimal | None = CENT, kind: str = "review") -> PaidCall:
    return PaidCall(kind, "anthropic", "claude-haiku-5-5", most)


def entries(engine: Engine) -> list[LedgerEntry]:
    with Session(engine) as session:
        return list(session.exec(select(LedgerEntry).order_by(col(LedgerEntry.reserved_at))))


def refusal(ledger: Ledger, call: PaidCall, request: AIRequest | None = None) -> str:
    with pytest.raises(CallRefused) as refused:
        ledger.reserve(call, request)
    return refused.value.reason


# --- Reserving and settling ---


def test_a_call_is_written_before_it_is_made_and_settled_with_its_exact_cost(
    engine: Engine, clock: Clock
) -> None:
    ledger, call, request = Ledger(engine, clock=clock), paid(Decimal("0.0029")), AIRequest(1)

    ledger.reserve(call, request)
    [reserved] = entries(engine)
    assert (reserved.status, reserved.reserved, reserved.cost) == (
        CallStatus.RESERVED,
        Decimal("0.0029"),
        None,
    )
    assert (reserved.developer_id, reserved.request_id) == (1, request.id)
    assert (reserved.kind, reserved.provider, reserved.model, reserved.reserved_at) == (
        "review",
        "anthropic",
        "claude-haiku-5-5",
        NOON,
    )

    clock.now += timedelta(seconds=2)
    assert ledger.settle(call, Outcome.ANSWERED, Decimal("0.000164"))
    [settled] = entries(engine)
    assert (settled.status, settled.cost) == (CallStatus.ANSWERED, Decimal("0.000164"))
    assert settled.settled_at == clock.now


def test_a_call_is_settled_once(engine: Engine) -> None:
    ledger, call = Ledger(engine), paid()
    ledger.reserve(call, None)

    assert ledger.settle(call, Outcome.REJECTED, Decimal(0))
    assert not ledger.settle(call, Outcome.UNCERTAIN, CENT)

    [entry] = entries(engine)
    assert (entry.status, entry.cost) == (CallStatus.REJECTED, 0)


@pytest.mark.parametrize("cost", ["-1", "NaN", "Infinity", "-Infinity"])
def test_a_cost_that_makes_no_sense_leaves_the_highest_one_spent(
    engine: Engine, clock: Clock, cost: str
) -> None:
    ledger = Ledger(engine, Budget(site_day=CENT), clock)
    ledger.reserve(call := paid(), None)

    assert ledger.settle(call, Outcome.ANSWERED, Decimal(cost))

    [entry] = entries(engine)
    assert (entry.status, entry.cost) == (CallStatus.ANSWERED, CENT)
    refusal(ledger, paid())


def test_amounts_are_exact_and_a_finer_one_is_rounded_up(engine: Engine, clock: Clock) -> None:
    ledger = Ledger(engine, clock=clock)
    for _ in range(10):  # ten times a tenth is one, unlike with floats
        ledger.reserve(paid(Decimal("0.1")), None)
    ledger.reserve(paid(Decimal("0.0000000001")), None)

    [spending] = ledger.spending(Period.YEAR)
    assert spending.spent == Decimal("1.000000001")


# --- The limits ---


@pytest.mark.parametrize(
    ("budget", "reason"),
    [
        (Budget(site_day=CENT), "Waystack's AI budget for today is used up"),
        (Budget(site_month=CENT), "Waystack's AI budget for this month is used up"),
        (Budget(site_year=CENT), "Waystack's AI budget for this year is used up"),
        (Budget(developer_day=CENT), "your AI allowance for today is used up"),
        (Budget(developer_month=CENT), "your AI allowance for this month is used up"),
        # The reason names the limit that resets last.
        (Budget(developer_day=CENT, developer_month=CENT), "your AI allowance for this month"),
    ],
)
def test_a_limit_may_be_reached_but_not_passed(
    engine: Engine, clock: Clock, budget: Budget, reason: str
) -> None:
    ledger = Ledger(engine, budget, clock)
    ledger.reserve(paid(CENT), AIRequest(1))

    assert refusal(ledger, paid(Decimal("0.000000001")), AIRequest(1)).startswith(reason)
    assert len(entries(engine)) == 1  # a refused call leaves nothing


def test_a_settled_call_gives_back_what_it_did_not_cost(engine: Engine, clock: Clock) -> None:
    ledger = Ledger(engine, Budget(site_day=CENT), clock)
    first = paid(CENT)
    ledger.reserve(first, None)
    refusal(ledger, paid(CENT))

    ledger.settle(first, Outcome.REJECTED, Decimal(0))

    ledger.reserve(paid(CENT), None)


def test_a_developer_spends_only_their_own_allowance_and_a_nameless_call_the_sites(
    engine: Engine, clock: Clock
) -> None:
    ledger = Ledger(engine, Budget(site_day=3 * CENT, developer_day=CENT), clock)
    ledger.reserve(paid(), AIRequest(1))
    assert "your AI allowance" in refusal(ledger, paid(), AIRequest(1))

    ledger.reserve(paid(), AIRequest(2))
    ledger.reserve(paid(), None)

    assert "Waystack's AI budget" in refusal(ledger, paid(), None)


@pytest.mark.parametrize(
    ("budget", "last", "first"),
    [
        (
            Budget(site_day=CENT),
            datetime(2026, 12, 25, 23, 59, 59, 999999, tzinfo=UTC),
            datetime(2026, 12, 26, tzinfo=UTC),
        ),
        (
            Budget(developer_month=CENT),
            datetime(2027, 2, 28, 23, 59, 59, 999999, tzinfo=UTC),
            datetime(2027, 3, 1, tzinfo=UTC),
        ),
        (
            Budget(site_year=CENT),
            datetime(2026, 12, 31, 23, 59, 59, 999999, tzinfo=UTC),
            datetime(2027, 1, 1, tzinfo=UTC),
        ),
    ],
)
def test_a_new_period_starts_at_midnight_utc_with_nothing_spent_and_nothing_carried_over(
    engine: Engine, clock: Clock, budget: Budget, last: datetime, first: datetime
) -> None:
    ledger = Ledger(engine, budget, clock)
    clock.now = last - timedelta(hours=1)
    before_midnight = paid()
    ledger.reserve(before_midnight, AIRequest(1))
    clock.now = last
    refusal(ledger, paid(), AIRequest(1))

    clock.now = first
    ledger.settle(before_midnight, Outcome.ANSWERED, CENT)  # it stays in the old period

    ledger.reserve(paid(), AIRequest(1))
    refusal(ledger, paid(Decimal("0.001")), AIRequest(1))


# --- Requests in a short time ---


def test_a_developer_makes_at_most_ten_ai_requests_a_minute(engine: Engine, clock: Clock) -> None:
    ledger = Ledger(engine, Budget(developer_day=Decimal(1)), clock)
    requests = [AIRequest(1) for _ in range(10)]
    for request in requests:
        ledger.reserve(paid(), request)

    assert refusal(ledger, paid(), AIRequest(1)) == TOO_MANY_REQUESTS
    ledger.reserve(paid(), requests[-1])  # a request under way makes its other calls
    ledger.reserve(paid(), AIRequest(2))

    clock.now += timedelta(minutes=1)
    ledger.reserve(paid(), AIRequest(1))


def test_a_developer_makes_at_most_two_market_checks_a_minute(engine: Engine, clock: Clock) -> None:
    ledger = Ledger(engine, Budget(developer_day=Decimal(1)), clock)
    for request in (AIRequest(1), AIRequest(1)):
        for _ in range(3):  # the parallel searches of one check
            ledger.reserve(paid(kind="search_posts"), request)

    assert refusal(ledger, paid(kind="search_posts"), AIRequest(1)) == TOO_MANY_REQUESTS
    ledger.reserve(paid(kind="review"), AIRequest(1))


def test_without_an_allowance_requests_are_not_counted(engine: Engine, clock: Clock) -> None:
    ledger = Ledger(engine, Budget(site_day=Decimal(1)), clock)

    for _ in range(12):
        ledger.reserve(paid(kind="search_posts"), AIRequest(1))


# --- A crash between the reservation and the answer ---


def test_a_reservation_nobody_settled_counts_as_spent_and_is_closed_later(
    engine: Engine, clock: Clock
) -> None:
    ledger = Ledger(engine, Budget(site_day=2 * CENT), clock)
    lost = paid()
    ledger.reserve(lost, None)

    clock.now += LOST_AFTER + timedelta(seconds=1)
    refusal(ledger, paid(2 * CENT))
    ledger.reserve(paid(), None)

    closed = entries(engine)[0]
    assert (closed.id, closed.status, closed.cost) == (lost.id, CallStatus.UNCERTAIN, CENT)
    assert not ledger.settle(lost, Outcome.REJECTED, Decimal(0))  # too late to give it back
    refusal(ledger, paid(Decimal("0.001")))


# --- The meter ---


def attempt(meter: LedgerMeter, call: PaidCall, developer_id: int | None = 1) -> AIRequest | None:
    """One paid call of a developer's request, as `ChatModels` and Tavily make it."""

    async def run() -> AIRequest | None:
        if developer_id is not None:
            ask_for(developer_id)
        try:
            async with metered(meter, call) as made:
                made.cost = Decimal("0.001")
        except CallRefused:
            pass
        return current_request()

    return asyncio.run(run())


def test_the_meter_writes_who_asked_and_what_it_cost(engine: Engine) -> None:
    request = attempt(LedgerMeter(Ledger(engine)), paid())

    [entry] = entries(engine)
    assert request is not None
    assert (entry.developer_id, entry.request_id) == (1, request.id)
    assert (entry.status, entry.cost) == (CallStatus.ANSWERED, Decimal("0.001"))
    assert (request.allowed, request.refused) == (1, 0)


def test_the_meter_notes_a_request_that_was_refused_everything(engine: Engine) -> None:
    request = attempt(LedgerMeter(Ledger(engine, Budget(site_day=CENT))), paid(2 * CENT))

    assert request is not None and request.paid_nothing


def test_an_unknown_price_is_refused_while_a_budget_applies_and_only_noted_without(
    engine: Engine,
) -> None:
    async def before(budget: Budget) -> None:
        await LedgerMeter(Ledger(engine, budget)).before(paid(None))

    with pytest.raises(CallRefused, match=UNKNOWN_PRICE):
        asyncio.run(before(Budget(site_day=CENT)))
    assert entries(engine) == []

    asyncio.run(before(Budget()))
    [entry] = entries(engine)
    assert (entry.reserved, entry.cost) == (None, None)


def test_a_free_local_model_is_neither_written_nor_limited(engine: Engine) -> None:
    ledger = Ledger(engine, Budget(site_day=CENT))
    ledger.reserve(paid(), None)  # the budget is used up

    request = attempt(LedgerMeter(ledger), paid(Decimal(0)))

    assert request is not None and request.refused == 0
    assert len(entries(engine)) == 1


def test_without_a_ledger_no_call_is_made_while_a_budget_applies(engine: Engine) -> None:
    with engine.begin() as connection:
        connection.execute(text("DROP TABLE paid_call"))

    async def before(budget: Budget) -> None:
        await LedgerMeter(Ledger(engine, budget)).before(paid())

    with pytest.raises(CallRefused, match=UNCHECKED):
        asyncio.run(before(Budget(site_day=CENT)))
    asyncio.run(before(Budget()))  # no budget: the call is made


def test_a_call_cancelled_while_it_is_reserved_is_given_back(
    engine: Engine, monkeypatch: pytest.MonkeyPatch
) -> None:
    ledger = Ledger(engine, Budget(site_day=CENT))
    started, go_on = threading.Event(), threading.Event()
    reserve = Ledger.reserve

    def slow_reserve(self: Ledger, call: PaidCall, request: AIRequest | None) -> None:
        started.set()
        assert go_on.wait(5)
        reserve(self, call, request)

    monkeypatch.setattr(Ledger, "reserve", slow_reserve)

    async def run() -> None:
        reserving = asyncio.create_task(LedgerMeter(ledger).before(paid()))
        await asyncio.to_thread(started.wait, 5)
        reserving.cancel()
        await asyncio.sleep(0)
        go_on.set()
        with pytest.raises(asyncio.CancelledError):
            await reserving

    asyncio.run(run())

    [entry] = entries(engine)
    assert (entry.status, entry.cost) == (CallStatus.REJECTED, 0)


@pytest.mark.parametrize("budget", [Budget(), Budget(site_day=CENT)])
def test_a_cancelled_call_stays_cancelled_when_giving_it_back_fails(
    engine: Engine,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    budget: Budget,
) -> None:
    ledger = Ledger(engine, budget)
    started, go_on = threading.Event(), threading.Event()
    reserve = Ledger.reserve
    made: list[bool] = []

    def slow_reserve(self: Ledger, call: PaidCall, request: AIRequest | None) -> None:
        started.set()
        assert go_on.wait(5)
        reserve(self, call, request)

    def no_settle(*_: object) -> bool:
        raise OperationalError("UPDATE paid_call", {}, Exception("private words"))

    monkeypatch.setattr(Ledger, "reserve", slow_reserve)
    monkeypatch.setattr(Ledger, "settle", no_settle)

    async def call_provider() -> None:
        async with metered(LedgerMeter(ledger), paid()):
            made.append(True)

    async def run() -> None:
        calling = asyncio.create_task(call_provider())
        await asyncio.to_thread(started.wait, 5)
        calling.cancel()
        await asyncio.sleep(0)
        go_on.set()
        with pytest.raises(asyncio.CancelledError):
            await calling

    asyncio.run(run())

    assert made == []
    assert "OperationalError" in caplog.text and "private words" not in caplog.text
    [entry] = entries(engine)
    assert entry.status is CallStatus.RESERVED  # it counts, and is closed as lost later


def test_the_parallel_calls_of_a_request_hold_one_connection_at_a_time(engine: Engine) -> None:
    ledger = Ledger(engine, Budget(site_day=5 * CENT))
    held: list[int] = []

    async def run() -> int:
        meter = LedgerMeter(ledger)

        async def one() -> bool:
            try:
                async with metered(meter, paid()):
                    held.append(engine.pool.checkedout())  # pyright: ignore[reportAttributeAccessIssue, reportUnknownMemberType, reportUnknownArgumentType]
                    await asyncio.sleep(0.05)
            except CallRefused:
                return False
            return True

        return sum(await asyncio.gather(*(one() for _ in range(20))))

    assert asyncio.run(run()) == 5
    assert max(held) <= 1


def test_the_report_shows_a_tiny_limit_in_full(engine: Engine, clock: Clock) -> None:
    ledger = Ledger(engine, Budget(site_day=Decimal("0.000001")), clock)

    assert "of 0.000001 USD (0%)" in spending_report(ledger, Period.DAY)


# --- What a developer has used of their allowance ---


def used(engine: Engine, ledger: Ledger, developer_id: int) -> list[tuple[Period, int, date]]:
    with Session(engine) as session:
        uses = ledger.allowance_use(session, developer_id)
    return [(use.period, use.percent, use.resets_on) for use in uses]


def test_a_developer_has_used_what_their_own_calls_cost_this_month_and_today(
    engine: Engine, clock: Clock
) -> None:
    ledger = Ledger(engine, Budget(developer_month=40 * CENT, developer_day=20 * CENT), clock)
    clock.now = NOON - timedelta(days=1)
    ledger.reserve(paid(10 * CENT), AIRequest(1))
    clock.now = NOON
    ledger.reserve(call := paid(9 * CENT), AIRequest(1))
    ledger.reserve(paid(20 * CENT), AIRequest(2))

    month, day = date(2027, 1, 1), date(2026, 12, 26)
    assert used(engine, ledger, 1) == [(Period.MONTH, 47, month), (Period.DAY, 45, day)]
    assert used(engine, ledger, 2) == [(Period.MONTH, 50, month), (Period.DAY, 100, day)]

    ledger.settle(call, Outcome.ANSWERED, CENT)  # its real cost
    assert used(engine, ledger, 1) == [(Period.MONTH, 27, month), (Period.DAY, 5, day)]
    clock.now += timedelta(days=1)
    assert used(engine, ledger, 1)[1] == (Period.DAY, 0, date(2026, 12, 27))


def test_without_an_allowance_there_is_nothing_to_show(engine: Engine, clock: Clock) -> None:
    ledger = Ledger(engine, Budget(site_day=CENT), clock)
    assert used(engine, ledger, 1) == []


@needs_postgres
def test_reading_the_allowance_does_not_wait_for_a_reservation(engine: Engine) -> None:
    ledger = Ledger(engine, Budget(developer_day=CENT))
    with Session(engine) as reserving:
        reserving.exec(select(func.pg_advisory_xact_lock(RESERVING)))
        with Session(engine) as session:
            session.exec(text("SET LOCAL statement_timeout = '2s'"))  # pyright: ignore[reportCallIssue, reportArgumentType]
            assert ledger.allowance_use(session, 1)


# --- Many requests at once, on a server with many connections ---


@needs_postgres
@pytest.mark.parametrize(
    ("budget", "developers"),
    [
        (Budget(site_day=10 * CENT), (1, 2)),
        (Budget(site_year=10 * CENT, site_month=Decimal(8)), (1, 2)),
        (Budget(developer_month=10 * CENT), (1,)),
    ],
)
def test_fifty_simultaneous_calls_with_room_for_ten_never_pass_the_limit(
    engine: Engine, budget: Budget, developers: tuple[int, ...]
) -> None:
    """As fifty processes would: each has its own connection, and none waits in the app."""
    many = create_engine(
        engine.url,
        pool_size=50,
        connect_args=connect_args(str(engine.url), busy_timeout_seconds=30),
    )
    requests = {developer: AIRequest(developer) for developer in developers}
    together = threading.Barrier(50, timeout=20)

    def reserve(number: int) -> UUID | None:
        call = paid()
        together.wait()
        try:
            Ledger(many, budget).reserve(call, requests[developers[number % len(developers)]])
        except CallRefused:
            return None
        return call.id

    with ThreadPoolExecutor(max_workers=50) as pool:
        made = {call_id for call_id in pool.map(reserve, range(50)) if call_id}
    many.dispose()

    assert len(made) == 10
    assert {entry.id for entry in entries(engine)} == made


@needs_postgres
def test_simultaneous_new_requests_never_pass_the_limit_of_requests(engine: Engine) -> None:
    ledger = Ledger(engine, Budget(developer_day=Decimal(1)))
    together = threading.Barrier(12, timeout=20)

    def check_market(_: int) -> bool:
        together.wait()
        try:
            ledger.reserve(paid(kind="search_posts"), AIRequest(1))
        except CallRefused:
            return False
        return True

    with ThreadPoolExecutor(max_workers=12) as pool:
        assert sum(pool.map(check_market, range(12))) == 2


@needs_postgres
def test_the_entry_stays_without_the_developer_when_they_are_deleted(engine: Engine) -> None:
    Ledger(engine).reserve(paid(), AIRequest(1))

    with Session(engine) as session:
        session.exec(delete(Developer).where(col(Developer.id) == 1))
        session.commit()

    [entry] = entries(engine)
    assert (entry.developer_id, entry.reserved) == (None, CENT)


# --- What the owner reads ---


def test_the_report_adds_up_each_period_by_kind(engine: Engine, clock: Clock) -> None:
    ledger = Ledger(engine, Budget(site_day=Decimal("0.80")), clock)
    for now, kind in (
        (datetime(2025, 12, 31, 23, 59, tzinfo=UTC), "review"),  # last year
        (datetime(2026, 11, 30, tzinfo=UTC), "review"),
        (datetime(2026, 12, 24, 23, 59, tzinfo=UTC), "search_posts"),
        (NOON, "review"),
    ):
        clock.now = now
        ledger.reserve(paid(kind=kind), None)

    def spent(period: Period) -> dict[str, Decimal]:
        return {row.kind: row.spent for row in ledger.spending(period)}

    assert spent(Period.DAY) == {"review": CENT}
    assert spent(Period.MONTH) == {"review": CENT, "search_posts": CENT}
    assert spent(Period.YEAR) == {"review": 2 * CENT, "search_posts": CENT}
    today = spending_report(ledger, Period.DAY)
    assert "since 2026-12-25" in today
    assert "0.0100 USD" in today
    assert "of 0.80 USD (1%)" in today
    assert "no site budget is set" in spending_report(ledger, Period.MONTH)
    assert "developer" not in today


def test_the_report_shows_the_most_one_developer_spent_and_names_nobody(
    engine: Engine, clock: Clock
) -> None:
    ledger = Ledger(engine, Budget(developer_day=20 * CENT), clock)
    for developer_id, most in ((1, CENT), (2, 4 * CENT), (2, 5 * CENT)):
        ledger.reserve(paid(most), AIRequest(developer_id))
    ledger.reserve(paid(15 * CENT), None)  # the app's own call: nobody's allowance

    today = spending_report(ledger, Period.DAY)

    assert "most by 1 developer (without deleted accounts) 0.0900 USD  of 0.20 USD (45%)" in today
