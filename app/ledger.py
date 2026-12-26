"""The ledger of paid AI and search calls, and the budget it keeps (ADR 0005, D58).

`Ledger` is plain database work: a call is written with its highest cost before it is made,
in one short transaction that also checks every limit, and settled once with its real cost.
What is spent is always the sum of the rows. `LedgerMeter` does both around every paid call
(`app.llm.paid_calls`).
"""

import asyncio
import logging
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from decimal import Decimal

from fastapi.concurrency import run_in_threadpool
from sqlalchemy import ColumnElement, Engine, func, update
from sqlalchemy.exc import SQLAlchemyError
from sqlmodel import Session, col, select

from app.domain.budget import (
    RATE_WINDOW,
    TOO_MANY_REQUESTS,
    UNCHECKED,
    UNKNOWN_PRICE,
    AllowanceUse,
    Budget,
    CallStatus,
    Period,
    SpendingLimit,
    in_dollars,
)
from app.kept_usage import counted_for
from app.llm.asking import AIRequest, current_request
from app.llm.failures import BudgetUsedUp, CallRefused
from app.llm.paid_calls import LogMeter, Outcome, PaidCall
from app.llm.prices import FREE
from app.models import LedgerEntry

logger = logging.getLogger(__name__)

RESERVING = 5_861_205  # the key of the Postgres advisory lock, used for nothing else
LOST_AFTER = timedelta(minutes=10)  # far longer than any request waits for its AI calls

# What an entry counts for: its real cost, and its highest one until that is known.
_COUNTED = func.coalesce(col(LedgerEntry.cost), col(LedgerEntry.reserved))


def _utc_now() -> datetime:
    return datetime.now(UTC)


@dataclass(frozen=True, slots=True)
class Spending:
    """What one kind of call cost in a period."""

    kind: str
    calls: int
    unpriced: int  # of these, the ones whose price is not known: they add nothing to `spent`
    spent: Decimal


@dataclass(frozen=True, slots=True)
class Ledger:
    engine: Engine
    budget: Budget = field(default_factory=Budget)
    clock: Callable[[], datetime] = _utc_now

    def reserve(self, call: PaidCall, request: AIRequest | None) -> None:
        """Write the call with its highest cost, or raise `CallRefused` when a limit would be
        passed. Reservations run one at a time, so what each one adds up is complete: on
        Postgres by a lock until the commit, on SQLite because the insert comes first and
        takes the write lock."""
        with Session(self.engine) as session:
            if self.engine.dialect.name == "postgresql":
                session.exec(select(func.pg_advisory_xact_lock(RESERVING)))
            now = self.clock()
            developer_id = request.developer_id if request else None
            session.add(
                LedgerEntry(
                    id=call.id,
                    developer_id=developer_id,
                    request_id=request.id if request else None,
                    kind=call.kind,
                    provider=call.provider,
                    model=call.model,
                    reserved=call.most,
                    reserved_at=now,
                )
            )
            session.flush()
            if refusal := self._refusal(session, call, request, now):
                session.rollback()
                raise refusal
            _settle_lost_calls(session, now)
            session.commit()

    def _refusal(
        self, session: Session, call: PaidCall, request: AIRequest | None, now: datetime
    ) -> CallRefused | None:
        """Why the call, already written in this transaction, may not be made."""
        if request is not None and self._asks_too_often(session, call, request, now):
            return CallRefused(TOO_MANY_REQUESTS)
        for limit in self.budget.limits:
            if not limit.per_developer:
                spent = _spent(session, limit.period.start(now))
            elif request is not None:
                spent = _spent_by(session, request.developer_id, limit.period.start(now))
            else:
                continue
            if spent > limit.most:
                return BudgetUsedUp(limit, now)
        return None

    def _asks_too_often(
        self, session: Session, call: PaidCall, request: AIRequest, now: datetime
    ) -> bool:
        """Whether the developer's other requests of the last minute leave no room for this."""
        counted = counted_for(session, request.developer_id)
        for limit in self.budget.request_limits:
            if limit.kind not in (None, call.kind):
                continue
            others = select(func.count(func.distinct(col(LedgerEntry.request_id)))).where(
                counted,
                col(LedgerEntry.reserved_at) > now - RATE_WINDOW,
                col(LedgerEntry.request_id) != request.id,
            )
            if limit.kind is not None:
                others = others.where(col(LedgerEntry.kind) == limit.kind)
            if session.exec(others).one() >= limit.most:
                return True
        return False

    def settle(self, call: PaidCall, outcome: Outcome, cost: Decimal | None) -> bool:
        """Replace the reservation by the real cost, once: False when it is settled already,
        or was never written. The call stays in the periods it was reserved in. A cost that makes
        no sense never gives budget back: the highest one is spent."""
        known = cost is None or (cost.is_finite() and cost >= FREE)
        with Session(self.engine) as session:
            settled = session.exec(
                update(LedgerEntry)
                .where(col(LedgerEntry.id) == call.id, _IS_OPEN)
                .values(
                    status=CallStatus(outcome.value),
                    cost=cost if known else LedgerEntry.reserved,
                    settled_at=self.clock(),
                )
            )
            session.commit()
            return settled.rowcount == 1

    def allowance_use(self, session: Session, developer_id: int) -> list[AllowanceUse]:
        """How much of each part of their allowance the developer has used, counted as `reserve`
        does; empty without an allowance. It only reads, over an index and without the lock."""
        now = self.clock()
        return [
            AllowanceUse(
                limit.period,
                min(100, limit.percent(_spent_by(session, developer_id, limit.period.start(now)))),
                limit.period.next_start(now),
            )
            for limit in self.budget.limits
            if limit.per_developer
        ]

    def most_by_one_developer(self, period: Period) -> Decimal:
        """What the developer who spent the most did spend in the current `period`. Deleted ones
        are left out: the fingerprint of an email serves the allowance and nothing else."""
        spent = func.sum(_COUNTED)
        query = (
            select(spent)
            .where(
                col(LedgerEntry.reserved_at) >= period.start(self.clock()),
                col(LedgerEntry.developer_id).is_not(None),
            )
            .group_by(col(LedgerEntry.developer_id))
        )
        with Session(self.engine) as session:
            return max((most or FREE for most in session.exec(query)), default=FREE)

    def spending(self, period: Period) -> list[Spending]:
        """What was spent in the current `period`, by kind of call."""
        kind = col(LedgerEntry.kind)
        query = (
            select(kind, func.count(), func.count(_COUNTED), func.sum(_COUNTED))
            .where(col(LedgerEntry.reserved_at) >= period.start(self.clock()))
            .group_by(kind)
            .order_by(kind)
        )
        with Session(self.engine) as session:
            return [
                Spending(name, calls, calls - priced, spent or FREE)
                for name, calls, priced, spent in session.exec(query)
            ]


_IS_OPEN = col(LedgerEntry.status) == CallStatus.RESERVED


def _spent(session: Session, since: datetime, *of: ColumnElement[bool]) -> Decimal:
    """The sum of the calls reserved from `since` on, open ones at their highest cost."""
    counted = select(func.sum(_COUNTED)).where(col(LedgerEntry.reserved_at) >= since, *of)
    return session.exec(counted).one() or FREE


def _spent_by(session: Session, developer_id: int, since: datetime) -> Decimal:
    """What counts for the developer's allowance."""
    return _spent(session, since, counted_for(session, developer_id))


def _settle_lost_calls(session: Session, now: datetime) -> None:
    """Close the reservations nobody settled, since the app stopped meanwhile: the call may
    have been billed, so its highest cost is spent, as it counted all along."""
    session.exec(
        update(LedgerEntry)
        .where(_IS_OPEN, col(LedgerEntry.reserved_at) < now - LOST_AFTER)
        .values(status=CallStatus.UNCERTAIN, cost=LedgerEntry.reserved, settled_at=now)
        .execution_options(synchronize_session=False)
    )


class LedgerMeter:
    """The app's `CallMeter`: every paid call goes through the ledger, and through its budget.
    While a budget applies, a call that cannot be written is not made. Without one, the ledger
    only takes notes. A free call (a local model) is neither written nor limited."""

    def __init__(self, ledger: Ledger) -> None:
        self._ledger = ledger
        self._log = LogMeter()
        # The parallel calls of a request wait here, not each with a thread and a connection.
        self._turn = asyncio.Lock()

    async def before(self, call: PaidCall) -> None:
        if call.most == FREE:
            return
        request = current_request()
        try:
            await self._reserve(call, request)
        except CallRefused:
            if request is not None:
                request.refused += 1
            raise
        if request is not None:
            request.allowed += 1

    async def _reserve(self, call: PaidCall, request: AIRequest | None) -> None:
        limited = bool(self._ledger.budget.limits)
        if limited and call.most is None:
            raise CallRefused(UNKNOWN_PRICE)
        try:
            async with self._turn:
                await self._write(call, request)
        except SQLAlchemyError as error:
            logger.error("Paid call %s not in the ledger (%s)", call.kind, type(error).__name__)
            if limited:
                raise CallRefused(UNCHECKED) from error

    async def _write(self, call: PaidCall, request: AIRequest | None) -> None:
        """Reserve in a thread. Cancelled meanwhile, the call is not made, but the thread goes
        on: wait for it, and take back what it reserved. If that fails, the reservation counts
        until it is closed as lost; the cancellation goes on either way."""
        writing = asyncio.ensure_future(run_in_threadpool(self._ledger.reserve, call, request))
        try:
            await asyncio.shield(writing)
        except asyncio.CancelledError:
            await asyncio.wait({writing})
            if writing.exception() is None:
                try:
                    await run_in_threadpool(self._ledger.settle, call, Outcome.REJECTED, FREE)
                except SQLAlchemyError as error:
                    logger.error(
                        "Cancelled call %s not given back (%s)", call.kind, type(error).__name__
                    )
            raise

    async def after(self, call: PaidCall, outcome: Outcome, cost: Decimal | None) -> None:
        await self._log.after(call, outcome, cost)
        if call.most == FREE:
            return
        async with self._turn:
            if not await run_in_threadpool(self._ledger.settle, call, outcome, cost):
                logger.warning("Paid call %s had no open entry in the ledger", call.kind)


def spending_report(ledger: Ledger, period: Period) -> str:
    """What was spent in the current `period`, for the owner: a line per kind of call, the total
    next to the site budget, and the most one developer spent next to the AI allowance."""
    rows = ledger.spending(period)
    total = sum((row.spent for row in rows), FREE)
    limits = {x.per_developer: x for x in ledger.budget.limits if x.period is period}
    site, allowance = limits.get(False), limits.get(True)
    of_budget = _of(site, total) if site else "no site budget is set"
    title = "Today" if period is Period.DAY else f"This {period}"
    lines = [f"{title} (since {period.start(ledger.clock()):%Y-%m-%d}, UTC)"]
    for row in rows:
        unpriced = f", {row.unpriced} of unknown price" if row.unpriced else ""
        lines.append(f"  {row.kind:<20} {row.spent:>10.4f} USD  {row.calls:>6} calls{unpriced}")
    lines.append(f"  {'total':<20} {total:>10.4f} USD  {of_budget}")
    if allowance:
        most = ledger.most_by_one_developer(period)
        label = "most by 1 developer (without deleted accounts)"
        lines.append(f"  {label} {most:.4f} USD  {_of(allowance, most)}")
    return "\n".join(lines)


def _of(limit: SpendingLimit, spent: Decimal) -> str:
    return f"of {in_dollars(limit.most)} USD ({limit.percent(spent)}%)"
