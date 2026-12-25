"""Warning the owner when the site has used 50, 80 and 100% of its AI budget for a day, a month
or a year (ADR 0005, D62): one log line and, where error reporting is on, one event.

A row per warning, claimed before it is given, makes it the only one in its period, with any
number of processes. `WarningMeter` does this next to the paid calls, never in their way.
"""

import asyncio
import logging
from collections.abc import Collection
from datetime import date
from decimal import Decimal

from fastapi.concurrency import run_in_threadpool
from sqlmodel import Session, col, select

from app.db import insert_into
from app.domain.budget import WARN_AT, Period, SiteWarning
from app.error_reporting import report_site_warning
from app.ledger import Ledger, spent_since
from app.llm.failures import BudgetUsedUp
from app.llm.paid_calls import CallMeter, Outcome, PaidCall
from app.models import BudgetWarning

logger = logging.getLogger(__name__)

SHUTDOWN_SECONDS = 5.0


def claim_warnings(ledger: Ledger, refused: Collection[BudgetUsedUp] = ()) -> list[SiteWarning]:
    """The warnings to give now, which no one else gives: at most one per limit, for the highest
    threshold passed. The lower ones are claimed with it, so they never follow it. A refused
    call used its limit up, whatever the sum: the sum stays just below the limit."""
    now = ledger.clock()
    with Session(ledger.engine) as session:
        used: dict[tuple[Period, date], int] = {}
        for limit in ledger.budget.limits:
            if not limit.per_developer:
                start = limit.period.start(now)
                used[limit.period, start.date()] = limit.percent(spent_since(session, start))
        for refusal in refused:
            if not refusal.limit.per_developer:
                used[refusal.limit.period, refusal.since.date()] = 100
        passed = {
            (period, since, percent)
            for (period, since), share in used.items()
            for percent in WARN_AT
            if share >= percent
        }
        if not passed:
            return []
        key = (col(BudgetWarning.period), col(BudgetWarning.since), col(BudgetWarning.percent))
        first_day = min(since for _, since, _ in passed)
        stored = session.exec(select(*key).where(col(BudgetWarning.since) >= first_day))
        given = {(period, since, percent) for period, since, percent in stored}
    # Mostly nothing is new, and then nothing is written. A new transaction, as SQLite cannot turn
    # a reading one into a writing one while others write. In one order, so none deadlock.
    new = sorted(passed - given)
    if not new:
        return []
    with Session(ledger.engine) as session:
        claim = (
            insert_into(session, BudgetWarning)
            .values([{"period": p, "since": s, "percent": n, "warned_at": now} for p, s, n in new])
            .on_conflict_do_nothing()
            .returning(*key)
        )
        claimed = [SiteWarning(*row) for row in session.exec(claim)]
        session.commit()
    highest: dict[tuple[Period, date], SiteWarning] = {}
    for warning in sorted(claimed, key=lambda warning: warning.percent):
        highest[warning.period, warning.since] = warning
    return list(highest.values())


class WarningMeter:
    """A `CallMeter` around the app's own that looks, after each call, whether a warning is due.
    It looks in the background, one look at a time for all the calls that ended meanwhile, and
    a look that fails is only logged: a paid call neither waits for it nor hears of it."""

    def __init__(self, meter: CallMeter, ledger: Ledger) -> None:
        self._meter = meter
        self._ledger = ledger
        self._refused: list[BudgetUsedUp] = []
        self._due = False
        self._looking: asyncio.Task[None] | None = None

    async def before(self, call: PaidCall) -> None:
        try:
            await self._meter.before(call)
        except BudgetUsedUp as refusal:
            if not refusal.limit.per_developer:
                self._refused.append(refusal)
                self._look()
            raise

    async def after(self, call: PaidCall, outcome: Outcome, cost: Decimal | None) -> None:
        await self._meter.after(call, outcome, cost)
        self._look()

    def _look(self) -> None:
        if all(limit.per_developer for limit in self._ledger.budget.limits):
            return
        self._due = True
        if self._looking is None or self._looking.done():
            self._looking = asyncio.create_task(self._look_while_due())

    async def _look_while_due(self) -> None:
        while self._due:
            self._due = False
            refused, self._refused = self._refused, []
            try:
                for warning in await run_in_threadpool(claim_warnings, self._ledger, refused):
                    logger.warning("%s (since %s, UTC)", warning.text, warning.since)
                    report_site_warning(warning)
            except Exception as error:  # whatever it is, the paid calls go on
                logger.error("The AI budget's warnings failed (%s)", type(error).__name__)

    async def finish(self) -> None:
        """Let a look under way end, before the app stops."""
        if self._looking is not None:
            await asyncio.wait({self._looking}, timeout=SHUTDOWN_SECONDS)
