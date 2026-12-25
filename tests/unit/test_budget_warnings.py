"""The owner's warnings at 50, 80 and 100% of a site limit (#261, D62): once per period, with any
number of processes, and never in the way of a paid call."""

import asyncio
import logging
import threading
import time
from collections.abc import Iterator, Sized
from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta
from decimal import Decimal

import pytest
from sqlalchemy import Engine, text
from sqlmodel import create_engine

import app.budget_warnings
from app.budget_warnings import LimitPeriod, WarningMeter, claim_warnings, site_periods
from app.db import connect_args
from app.domain.budget import WARN_AT, Budget, Period, SiteWarning
from app.ledger import Ledger, LedgerMeter
from app.llm.asking import ask_for
from app.llm.failures import CallRefused
from app.llm.paid_calls import Outcome, PaidCall, metered
from tests.databases import needs_postgres
from tests.unit.test_ledger import CENT, NOON, Clock, entries, paid
from tests.unit.test_ledger import clock as clock  # fixtures
from tests.unit.test_ledger import engine as engine

TODAY = NOON.date()
LOGGER = "app.budget_warnings"


def percents(warnings: list[SiteWarning]) -> list[tuple[Period, int]]:
    return [(warning.period, warning.percent) for warning in warnings]


def spend(ledger: Ledger, cents: int) -> list[tuple[Period, int]]:
    """One settled call; the warnings that are due after it."""
    call = paid(cents * CENT)
    ledger.reserve(call, None)
    ledger.settle(call, Outcome.ANSWERED, call.most)
    return percents(claim_warnings(ledger))


def test_each_threshold_is_claimed_once_in_each_period(engine: Engine, clock: Clock) -> None:
    ledger = Ledger(engine, Budget(site_day=10 * CENT), clock)

    assert spend(ledger, 4) == []
    assert spend(ledger, 1) == [(Period.DAY, 50)]
    assert spend(ledger, 2) == []
    assert spend(ledger, 1) == [(Period.DAY, 80)]
    assert spend(ledger, 2) == [(Period.DAY, 100)]
    assert claim_warnings(ledger) == []

    clock.now += timedelta(days=1)
    assert claim_warnings(ledger) == []
    assert spend(ledger, 5) == [(Period.DAY, 50)]


def test_a_jump_over_several_thresholds_is_one_warning(engine: Engine, clock: Clock) -> None:
    ledger = Ledger(engine, Budget(site_day=10 * CENT, site_month=16 * CENT), clock)

    assert sorted(spend(ledger, 9)) == [(Period.DAY, 80), (Period.MONTH, 50)]
    assert claim_warnings(ledger) == []


def test_a_refusal_for_calls_under_way_leaves_the_lower_thresholds_open(
    engine: Engine, clock: Clock
) -> None:
    """Calls count at their highest cost until they end: here they cost almost nothing."""
    ledger = Ledger(engine, Budget(site_day=10 * CENT), clock)
    ledger.reserve(under_way := paid(10 * CENT), None)
    [limit] = ledger.budget.limits

    [warning] = claim_warnings(ledger, [LimitPeriod.of(limit, NOON)])
    assert warning.percent == 100
    assert "AI calls are refused" in warning.text
    assert "under way at their highest cost" in warning.text

    ledger.settle(under_way, Outcome.ANSWERED, Decimal("0.001"))
    assert spend(ledger, 5) == [(Period.DAY, 50)]
    assert spend(ledger, 3) == [(Period.DAY, 80)]


def test_a_call_that_ran_over_midnight_warns_for_the_day_it_was_reserved_in(
    engine: Engine, clock: Clock
) -> None:
    ledger = Ledger(engine, Budget(site_day=10 * CENT), clock)
    clock.now = NOON.replace(hour=23, minute=59)
    call_time = clock.now
    ledger.reserve(call := paid(9 * CENT), None)
    clock.now += timedelta(minutes=2)
    ledger.settle(call, Outcome.ANSWERED, 8 * CENT)

    [warning] = claim_warnings(ledger, settled=site_periods(ledger, call_time))
    assert (warning.since, warning.percent) == (TODAY, 80)


def test_a_refusal_just_before_midnight_belongs_to_the_day_it_was_refused_in(
    engine: Engine, clock: Clock
) -> None:
    ledger = Ledger(engine, Budget(site_day=CENT), clock)
    refused = LimitPeriod.of(ledger.budget.limits[0], NOON)
    clock.now += timedelta(days=1)

    assert claim_warnings(ledger, [refused]) == [SiteWarning(Period.DAY, TODAY, CENT, 100)]


def test_a_changed_limit_warns_afresh_once_for_each_amount(engine: Engine, clock: Clock) -> None:
    def with_limit(cents: int) -> Ledger:
        return Ledger(engine, Budget(site_year=cents * CENT), clock)

    assert spend(with_limit(10), 8) == [(Period.YEAR, 80)]
    assert percents(claim_warnings(with_limit(16))) == [(Period.YEAR, 50)]
    assert claim_warnings(with_limit(16)) == []
    assert claim_warnings(with_limit(10)) == []


@needs_postgres
def test_simultaneous_processes_give_each_warning_once(engine: Engine, clock: Clock) -> None:
    """Each has a connection of its own, and all of them see the limits passed at once."""
    budget = Budget(site_day=10 * CENT, site_month=10 * CENT, site_year=16 * CENT)
    ledger = Ledger(engine, budget, clock)
    ledger.reserve(call := paid(9 * CENT), None)
    ledger.settle(call, Outcome.ANSWERED, call.most)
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
    assert len(shares) == len(set(shares))
    assert set(shares) <= set(WARN_AT)
    assert 100 in shares
    lines = [record.getMessage() for record in caplog.records if record.name == LOGGER]
    assert len(lines) == len(shares)
    assert (
        "AI calls are refused: the site's AI budget for the day is reached, with the calls under"
        " way at their highest cost; some may fit again once those end"
        " (limit 0.095 USD, since 2026-12-25, UTC)"
    ) in lines


def test_a_developers_used_up_allowance_is_no_warning_for_the_owner(
    engine: Engine, clock: Clock, warned: list[SiteWarning]
) -> None:
    meter = meter_of(Ledger(engine, Budget(site_day=100 * CENT, developer_day=CENT), clock))

    async def run() -> None:
        ask_for(1)
        await make(meter, paid())
        with pytest.raises(CallRefused, match="your AI allowance"):
            await make(meter, paid())
        await meter.finish()

    asyncio.run(run())
    assert warned == []


def over_midnight(clock: Clock, meter: WarningMeter, call: PaidCall) -> None:
    """The call is reserved a minute before midnight and answered a minute after it."""

    async def run() -> None:
        clock.now = NOON.replace(hour=23, minute=59)
        async with metered(meter, call) as made:
            made.cost = call.most
            clock.now += timedelta(minutes=2)
        await meter.finish()

    asyncio.run(run())


def test_the_meter_warns_for_the_day_a_call_over_midnight_was_reserved_in(
    engine: Engine, clock: Clock, warned: list[SiteWarning]
) -> None:
    ledger = Ledger(engine, Budget(site_day=10 * CENT), clock)
    over_midnight(clock, meter_of(ledger), paid(8 * CENT))

    assert warned == [SiteWarning(Period.DAY, TODAY, 10 * CENT, 80)]


def test_what_a_new_day_costs_does_not_count_for_the_one_before(
    engine: Engine, clock: Clock, warned: list[SiteWarning]
) -> None:
    ledger = Ledger(engine, Budget(site_day=10 * CENT), clock)
    clock.now = NOON + timedelta(days=1)
    ledger.reserve(new := paid(4 * CENT), None)
    ledger.settle(new, Outcome.ANSWERED, new.most)
    over_midnight(clock, meter_of(ledger), paid(4 * CENT))

    assert warned == []


def test_a_failed_look_leaves_its_settled_calls_to_the_next(
    engine: Engine, clock: Clock, warned: list[SiteWarning], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The next look comes at noon, when nothing else points to the day before."""
    ledger = Ledger(engine, Budget(site_day=10 * CENT), clock)
    meter = meter_of(ledger)

    def fail(*_: object) -> list[SiteWarning]:
        raise RuntimeError

    with monkeypatch.context() as broken:
        broken.setattr(app.budget_warnings, "claim_warnings", fail)
        over_midnight(clock, meter, paid(8 * CENT))
    assert warned == []
    clock.now = NOON + timedelta(days=1)

    async def run() -> None:
        await make(meter, paid())
        await meter.finish()

    asyncio.run(run())
    assert warned == [SiteWarning(Period.DAY, TODAY, 10 * CENT, 80)]


def test_after_a_long_failure_one_look_covers_all_its_calls(
    engine: Engine, clock: Clock, monkeypatch: pytest.MonkeyPatch
) -> None:
    """What is kept does not grow with the calls: periods, not the calls themselves."""
    budget = Budget(site_day=100 * CENT, site_month=100 * CENT, site_year=100 * CENT)
    meter = meter_of(Ledger(engine, budget, clock))
    kept: list[int] = []

    def fail(ledger: Ledger, refused: Sized, settled: Sized) -> list[SiteWarning]:
        kept.append(len(settled))
        raise RuntimeError

    monkeypatch.setattr(app.budget_warnings, "claim_warnings", fail)

    async def run() -> None:
        for _ in range(8):
            await make(meter, paid())
            await meter.finish()

    asyncio.run(run())
    assert kept == [3] * 8


def test_a_free_call_is_no_reason_to_look(engine: Engine, clock: Clock) -> None:
    meter = meter_of(Ledger(engine, Budget(site_day=CENT), clock))

    async def run() -> None:
        await make(meter, paid(Decimal(0)))
        assert len(asyncio.all_tasks()) == 1

    asyncio.run(run())


def test_a_failed_look_leaves_its_refusal_to_the_next(
    engine: Engine, clock: Clock, warned: list[SiteWarning], monkeypatch: pytest.MonkeyPatch
) -> None:
    ledger = Ledger(engine, Budget(site_day=10 * CENT), clock)
    meter = meter_of(ledger)

    def fail(*_: object) -> list[SiteWarning]:
        raise RuntimeError

    async def run() -> None:
        with monkeypatch.context() as broken:
            broken.setattr(app.budget_warnings, "claim_warnings", fail)
            with pytest.raises(CallRefused):
                await make(meter, paid(11 * CENT))
            await meter.finish()
        assert warned == []
        await make(meter, paid())
        await meter.finish()

    asyncio.run(run())
    assert percents(warned) == [(Period.DAY, 100)]


def test_a_report_that_fails_stops_no_other_warning(
    engine: Engine,
    clock: Clock,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    logged_before: list[int] = []

    def report(warning: SiteWarning) -> None:
        logged_before.append(caplog.text.count("(limit "))
        raise RuntimeError("dev@example.com")

    monkeypatch.setattr(app.budget_warnings, "report_site_warning", report)
    budget = Budget(site_day=CENT, site_month=CENT, site_year=CENT)
    meter = meter_of(Ledger(engine, budget, clock))

    async def run() -> None:
        await make(meter, paid())
        await meter.finish()

    asyncio.run(run())
    assert logged_before == [3, 3, 3]  # all of them were in the log already
    assert "dev@example.com" not in caplog.text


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
    assert ("warnings failed" if broken == "no table" else "was not reported") in caplog.text
    assert "dev@example.com" not in caplog.text


def test_a_slow_warning_delays_no_paid_call(
    engine: Engine, clock: Clock, monkeypatch: pytest.MonkeyPatch
) -> None:
    looking, go_on, looks = threading.Event(), threading.Event(), list[date]()

    def slow(*_: object) -> list[SiteWarning]:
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
