"""The owner's warnings at 50, 80 and 100% of a site limit (#261, D62): once per period, with any
number of processes, and never in the way of a paid call."""

import asyncio
import logging
import threading
import time
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta
from decimal import Decimal

import pytest
from sqlalchemy import Engine, text
from sqlmodel import create_engine

import app.budget_warnings
from app.budget_warnings import WarningMeter, claim_warnings
from app.db import connect_args
from app.domain.budget import WARN_AT, Budget, Period, SiteWarning
from app.ledger import Ledger, LedgerMeter
from app.llm.asking import ask_for
from app.llm.failures import BudgetUsedUp, CallRefused
from app.llm.paid_calls import PaidCall, metered
from tests.databases import needs_postgres
from tests.unit.test_ledger import CENT, NOON, Clock, entries, paid
from tests.unit.test_ledger import clock as clock  # fixtures
from tests.unit.test_ledger import engine as engine

TODAY = NOON.date()
LOGGER = "app.budget_warnings"


def percents(warnings: list[SiteWarning]) -> list[tuple[Period, int]]:
    return [(warning.period, warning.percent) for warning in warnings]


def test_each_threshold_is_claimed_once_in_each_period(engine: Engine, clock: Clock) -> None:
    ledger = Ledger(engine, Budget(site_day=10 * CENT), clock)

    def after(cents: int) -> list[tuple[Period, int]]:
        ledger.reserve(paid(cents * CENT), None)
        return percents(claim_warnings(ledger))

    assert after(4) == []
    assert after(1) == [(Period.DAY, 50)]
    assert after(2) == []
    assert after(1) == [(Period.DAY, 80)]
    assert after(2) == [(Period.DAY, 100)]
    assert claim_warnings(ledger) == []

    clock.now += timedelta(days=1)
    assert claim_warnings(ledger) == []
    assert after(5) == [(Period.DAY, 50)]


def test_a_jump_over_several_thresholds_is_one_warning(engine: Engine, clock: Clock) -> None:
    ledger = Ledger(engine, Budget(site_day=10 * CENT, site_month=16 * CENT), clock)
    ledger.reserve(paid(9 * CENT), None)

    assert sorted(percents(claim_warnings(ledger))) == [(Period.DAY, 80), (Period.MONTH, 50)]
    assert claim_warnings(ledger) == []


def test_an_allowance_used_up_is_no_warning_for_the_owner(engine: Engine, clock: Clock) -> None:
    ledger = Ledger(engine, Budget(site_day=100 * CENT, developer_day=CENT), clock)
    ledger.reserve(paid(), None)
    allowance = ledger.budget.limits[0]

    assert claim_warnings(ledger, [BudgetUsedUp(allowance, NOON)]) == []


def test_a_refusal_just_before_midnight_belongs_to_the_day_it_was_refused_in(
    engine: Engine, clock: Clock
) -> None:
    ledger = Ledger(engine, Budget(site_day=CENT), clock)
    refused = BudgetUsedUp(ledger.budget.limits[0], NOON)
    clock.now += timedelta(days=1)

    assert claim_warnings(ledger, [refused]) == [SiteWarning(Period.DAY, TODAY, 100)]


@needs_postgres
def test_simultaneous_processes_give_each_warning_once(engine: Engine, clock: Clock) -> None:
    """Each has a connection of its own, and all of them see the limits passed at once."""
    budget = Budget(site_day=10 * CENT, site_month=10 * CENT, site_year=16 * CENT)
    Ledger(engine, budget, clock).reserve(paid(9 * CENT), None)
    many = create_engine(
        engine.url,
        pool_size=30,
        connect_args=connect_args(str(engine.url), busy_timeout_seconds=30),
    )
    together = threading.Barrier(30, timeout=20)

    def claim(_: int) -> list[SiteWarning]:
        together.wait()
        return claim_warnings(Ledger(many, budget, clock))

    with ThreadPoolExecutor(max_workers=30) as pool:
        given = [warning for warnings in pool.map(claim, range(30)) for warning in warnings]
    many.dispose()

    assert sorted(percents(given)) == [(Period.DAY, 80), (Period.MONTH, 80), (Period.YEAR, 50)]


# --- Next to the paid calls ---


@pytest.fixture
def warned(monkeypatch: pytest.MonkeyPatch) -> Iterator[list[SiteWarning]]:
    """What went to error reporting."""
    sent: list[SiteWarning] = []
    monkeypatch.setattr(app.budget_warnings, "report_site_warning", sent.append)
    yield sent


def meter_of(ledger: Ledger) -> WarningMeter:
    return WarningMeter(LedgerMeter(ledger), ledger)


async def make(meter: WarningMeter, call: PaidCall) -> None:
    async with metered(meter, call) as made:
        made.cost = call.most


def test_calls_at_once_and_refused_ones_warn_once_each(
    engine: Engine, clock: Clock, warned: list[SiteWarning], caplog: pytest.LogCaptureFixture
) -> None:
    """The last call does not fit, so 100% is never reached by the sum: the refusal counts."""
    meter = meter_of(Ledger(engine, Budget(site_day=Decimal("0.095")), clock))

    async def run() -> list[BaseException | None]:
        ask_for(1)
        made = await asyncio.gather(
            *(make(meter, paid()) for _ in range(12)), return_exceptions=True
        )
        await meter.finish()
        return made

    with caplog.at_level(logging.WARNING, logger=LOGGER):
        results = asyncio.run(run())

    assert sum(isinstance(result, CallRefused) for result in results) == 3
    shares = [warning.percent for warning in warned]
    assert shares == sorted(set(shares))
    assert set(shares) <= set(WARN_AT)
    assert shares[-1] == 100
    lines = [record.getMessage() for record in caplog.records if record.name == LOGGER]
    assert len(lines) == len(shares)
    assert lines[-1] == "The site's AI budget for the day is used up (since 2026-12-25, UTC)"


@pytest.mark.parametrize("broken", ["no table", "reporting"])
def test_a_warning_that_fails_never_breaks_a_paid_call(
    engine: Engine,
    clock: Clock,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    broken: str,
) -> None:
    if broken == "no table":
        with engine.begin() as connection:
            connection.execute(text("DROP TABLE budget_warning"))
    else:

        def fail(_: SiteWarning) -> None:
            raise RuntimeError("dev@example.com")

        monkeypatch.setattr(app.budget_warnings, "report_site_warning", fail)
    meter = meter_of(Ledger(engine, Budget(site_day=2 * CENT), clock))

    async def run() -> None:
        await make(meter, paid())
        await meter.finish()
        await make(meter, paid())
        await meter.finish()

    asyncio.run(run())

    assert [entry.cost for entry in entries(engine)] == [CENT, CENT]
    assert "warnings failed" in caplog.text
    assert "dev@example.com" not in caplog.text


def test_a_slow_warning_delays_no_paid_call(
    engine: Engine, clock: Clock, monkeypatch: pytest.MonkeyPatch
) -> None:
    looking, go_on, looks = threading.Event(), threading.Event(), list[date]()

    def slow(ledger: Ledger, refused: object) -> list[SiteWarning]:
        looks.append(TODAY)
        looking.set()
        assert go_on.wait(10)
        return []

    monkeypatch.setattr(app.budget_warnings, "claim_warnings", slow)
    meter = meter_of(Ledger(engine, Budget(site_day=100 * CENT), clock))

    async def run() -> float:
        await make(meter, paid())
        assert await asyncio.to_thread(looking.wait, 5)
        started = time.monotonic()
        for _ in range(5):
            await make(meter, paid())
        elapsed = time.monotonic() - started
        go_on.set()
        await meter.finish()
        return elapsed

    assert asyncio.run(run()) < 5
    assert len(entries(engine)) == 6
    assert len(looks) == 2  # one look for the five calls that ended during the first


def test_without_a_site_limit_nothing_looks(engine: Engine, clock: Clock) -> None:
    meter = meter_of(Ledger(engine, Budget(developer_day=CENT), clock))

    async def run() -> None:
        await make(meter, paid())
        assert len(asyncio.all_tasks()) == 1

    asyncio.run(run())
