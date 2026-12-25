"""Warning the owner when the site has used 50, 80 and 100% of its AI budget for a day, a month
or a year (ADR 0005, D62): one log line and, where error reporting is on, one event.

A row per warning, claimed before it is given, makes it the only one in its period for that
amount of the limit, with any number of processes. `WarningMeter` does this next to
the paid calls, never in their way.
"""

import asyncio
import logging
from collections.abc import Collection
from dataclasses import asdict, astuple, dataclass
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Self

from fastapi.concurrency import run_in_threadpool
from sqlalchemy import func
from sqlmodel import Session, col, select

from app.db import insert_into
from app.domain.budget import WARN_AT, Period, SiteWarning, SpendingLimit, in_dollars
from app.error_reporting import report_site_warning
from app.ledger import LOST_AFTER, Ledger
from app.llm.failures import BudgetUsedUp
from app.llm.paid_calls import CallMeter, Outcome, PaidCall
from app.llm.prices import FREE
from app.models import BudgetWarning, LedgerEntry

logger = logging.getLogger(__name__)

SHUTDOWN_SECONDS = 5.0


@dataclass(frozen=True, slots=True)
class LimitPeriod:
    """A site limit in one of its periods."""

    limit: SpendingLimit
    start: datetime

    @classmethod
    def of(cls, limit: SpendingLimit, now: datetime) -> Self:
        return cls(limit, limit.period.start(now))

    def warning(self, percent: int) -> SiteWarning:
        return SiteWarning(self.limit.period, self.start.date(), self.limit.most, percent)


def site_periods(ledger: Ledger, *moments: datetime) -> set[LimitPeriod]:
    """The period of each site limit that each moment is in."""
    site = [limit for limit in ledger.budget.limits if not limit.per_developer]
    return {LimitPeriod.of(limit, moment) for limit in site for moment in moments}


def claim_warnings(
    ledger: Ledger, refused: Collection[LimitPeriod] = (), settled: Collection[LimitPeriod] = ()
) -> list[SiteWarning]:
    """The warnings to give now, which no one else gives: at most one per limit and period, for
    the highest threshold passed; the lower ones passed with it are claimed too, so they never
    follow it. It looks at the current periods and at those of `settled` calls, which ended if a
    call ran over midnight.

    The sum is of real costs, without the calls under way. A limit in `refused` is reached,
    whatever the sum says: the call that would pass it is never made."""
    now = ledger.clock()
    with Session(ledger.engine) as session:
        passed = {used.warning(100) for used in refused}
        for used in site_periods(ledger, now) | set(settled):
            share = used.limit.percent(_settled_cost(session, used))
            passed |= {used.warning(percent) for percent in WARN_AT if share >= percent}
        if not passed:
            return []
        first_day = min(warning.since for warning in passed)
        given = session.exec(select(*_KEY).where(col(BudgetWarning.since) >= first_day))
        new = passed - {SiteWarning(*key) for key in given}
    if not new:  # as after most calls: then nothing is written
        return []
    claimed = _claim(ledger, new, now)
    highest: dict[tuple[Period, date, Decimal], SiteWarning] = {}
    for warning in sorted(claimed, key=lambda warning: warning.percent):
        highest[warning.period, warning.since, warning.most] = warning
    return list(highest.values())


_KEY = (
    col(BudgetWarning.period),
    col(BudgetWarning.since),
    col(BudgetWarning.most),
    col(BudgetWarning.percent),
)


def _settled_cost(session: Session, used: LimitPeriod) -> Decimal:
    """What the settled calls reserved in the period cost."""
    reserved_at = col(LedgerEntry.reserved_at)
    query = select(func.sum(col(LedgerEntry.cost))).where(reserved_at >= used.start)
    end = used.limit.period.next_start(used.start)
    query = query.where(reserved_at < datetime(end.year, end.month, end.day, tzinfo=UTC))
    return session.exec(query).one() or FREE


def _claim(ledger: Ledger, new: Collection[SiteWarning], now: datetime) -> list[SiteWarning]:
    """Those of `new` no other process claimed before. In a transaction of its own, as SQLite
    cannot turn a reading one into a writing one while others write; and always in one order, so
    that no two wait for each other."""
    rows = [asdict(warning) | {"warned_at": now} for warning in sorted(new, key=astuple)]
    with Session(ledger.engine) as session:
        insert = insert_into(session, BudgetWarning).values(rows)
        claim = insert.on_conflict_do_nothing().returning(*_KEY)
        claimed = [SiteWarning(*key) for key in session.exec(claim)]
        session.commit()
    return claimed


class WarningMeter:
    """A `CallMeter` around the app's own that looks, after each call, whether a warning is due.
    It looks in the background, one look at a time for all the calls that ended meanwhile: a paid
    call neither waits for it nor hears of it. What a failed look was about is left to the next."""

    def __init__(self, meter: CallMeter, ledger: Ledger) -> None:
        self._meter = meter
        self._ledger = ledger
        self._refused: set[LimitPeriod] = set()
        self._settled: set[LimitPeriod] = set()
        self._looking: asyncio.Task[None] | None = None

    async def before(self, call: PaidCall) -> None:
        try:
            await self._meter.before(call)
        except BudgetUsedUp as refusal:
            if not refusal.limit.per_developer:
                self._refused.add(LimitPeriod(refusal.limit, refusal.since))
                self._look()
            raise

    async def after(self, call: PaidCall, outcome: Outcome, cost: Decimal | None) -> None:
        await self._meter.after(call, outcome, cost)
        now = self._ledger.clock()
        # No call takes as long as `LOST_AFTER`, so this one was reserved since then.
        if call.most != FREE and (periods := site_periods(self._ledger, now, now - LOST_AFTER)):
            self._settled |= periods
            self._look()

    def _look(self) -> None:
        if self._looking is None or self._looking.done():
            self._looking = asyncio.create_task(self._look_while_due())

    async def _look_while_due(self) -> None:
        while self._refused or self._settled:
            refused, self._refused = self._refused, set()
            settled, self._settled = self._settled, set()
            try:
                due = await run_in_threadpool(claim_warnings, self._ledger, refused, settled)
            except Exception as error:  # whatever it is, the paid calls go on
                logger.error("The AI budget's warnings failed (%s)", type(error).__name__)
                self._refused |= refused
                self._settled |= settled
                return  # the next call looks again
            for warning in due:  # they are claimed: nobody else will give them
                logger.warning(
                    "%s (limit %s USD, since %s, UTC)",
                    warning.text,
                    in_dollars(warning.most),
                    warning.since,
                )
            for warning in due:
                try:
                    report_site_warning(warning)
                except Exception as error:
                    logger.error("A budget warning was not reported (%s)", type(error).__name__)

    async def finish(self) -> None:
        """Let a look under way end, before the app stops."""
        if self._looking is not None:
            await asyncio.wait({self._looking}, timeout=SHUTDOWN_SECONDS)
