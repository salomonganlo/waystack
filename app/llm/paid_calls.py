"""The one place every paid call passes: each attempt at a chat model, retries and fallback
models included, and each Tavily search or page read, is made inside `metered`.

A `CallMeter` hears of an attempt before it is made, with the most it can cost, and after it,
with what it cost. Before it, the meter may raise `CallRefused`: the call is then not made,
and its caller falls back as after any failure, with the refusal's reason. The app's meter is
the ledger with its budget (`app.ledger`); `LogMeter` refuses nothing and logs the numbers.

A meter only ever gets the kind of call, the model, amounts and the outcome: never a prompt,
an answer, a search query or a link.
"""

import asyncio
import logging
from collections.abc import AsyncGenerator, Coroutine
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from decimal import Decimal
from enum import StrEnum
from typing import Protocol
from uuid import UUID, uuid4

from app.llm.failures import http_status
from app.llm.prices import FREE

logger = logging.getLogger(__name__)


class Outcome(StrEnum):
    ANSWERED = "answered"  # the provider did the work, whether or not the answer was usable
    REJECTED = "rejected"  # the provider turned the request down before doing any work
    UNCERTAIN = "uncertain"  # timed out, cancelled or failed: it may have been billed


@dataclass(frozen=True, slots=True)
class PaidCall:
    """One attempt at a paid call. `most` is what it can cost at most, in US dollars; None
    when the price is not known, so a meter with a budget must refuse it."""

    kind: str  # the graph node, or which Tavily call
    provider: str
    model: str
    most: Decimal | None
    id: UUID = field(default_factory=uuid4)


class CallMeter(Protocol):
    """Hears of every attempt. Both methods run on the event loop: database work goes
    through `run_in_threadpool`."""

    async def before(self, call: PaidCall) -> None:
        """Called before the attempt. Raise `CallRefused` to stop it; any other error stops
        it too. `after` follows only when this returned: an attempt cancelled in here
        was never made."""
        ...

    async def after(self, call: PaidCall, outcome: Outcome, cost: Decimal | None) -> None:
        """Called once after the attempt. A cancelled request waits for it; cancelled again
        meanwhile, it goes on, and this finishes by itself unless the app stops.
        `cost` is what it really cost; `call.most` when that is not known."""
        ...


class LogMeter:
    """Allows every call and logs its numbers."""

    async def before(self, call: PaidCall) -> None:
        pass

    async def after(self, call: PaidCall, outcome: Outcome, cost: Decimal | None) -> None:
        logger.info(
            "Paid call %s (%s:%s) %s: cost %s USD, at most %s USD",
            call.kind,
            call.provider,
            call.model,
            outcome,
            _amount(cost),
            _amount(call.most),
        )


def _amount(amount: Decimal | None) -> str:
    return "unknown" if amount is None else f"{amount:f}"


@dataclass(slots=True)
class Attempt:
    """What the code that makes the call finds out about it, for the meter."""

    cost: Decimal | None = None  # what the provider's reported usage comes to
    outcome: Outcome | None = None  # when set, stands whatever error follows


# Statuses that turn a request down before any work: a bad request, key, permission, address
# or size, and too many requests; 432 and 433 are Tavily's plan and spending limits.
_REJECTED = frozenset({400, 401, 403, 404, 413, 422, 429, 432, 433})


def failed_outcome(status: int | None) -> Outcome:
    """The outcome of a call that failed with this HTTP status (None without one)."""
    return Outcome.REJECTED if status in _REJECTED else Outcome.UNCERTAIN


@asynccontextmanager
async def metered(meter: CallMeter, call: PaidCall) -> AsyncGenerator[Attempt]:
    """The scope of one attempt: `meter` may refuse it on entry, and hears how it went."""
    await meter.before(call)
    attempt = Attempt()
    try:
        yield attempt
    except BaseException as error:  # a cancelled call may be billed too
        attempt.outcome = attempt.outcome or failed_outcome(http_status(error))
        raise
    finally:
        outcome = attempt.outcome or Outcome.ANSWERED
        await _uninterrupted(_report(meter, call, outcome, _real_cost(call, attempt, outcome)))


def _real_cost(call: PaidCall, attempt: Attempt, outcome: Outcome) -> Decimal | None:
    if attempt.cost is not None:
        return attempt.cost
    return FREE if outcome is Outcome.REJECTED else call.most


async def _report(meter: CallMeter, call: PaidCall, outcome: Outcome, cost: Decimal | None) -> None:
    if cost is not None and call.most is not None and cost > call.most:
        logger.warning("Paid call %s cost more than its computed maximum", call.kind)
    try:
        await meter.after(call, outcome, cost)
    except Exception as error:  # the answer is paid for: a failing meter must not lose it
        logger.error("Paid call %s could not be recorded (%s)", call.kind, type(error).__name__)


_running: set[asyncio.Task[None]] = set()  # the event loop itself keeps weak references only


async def _uninterrupted(work: Coroutine[None, None, None]) -> None:
    """Runs `work` to its end; a cancellation meanwhile goes on after it, and a second one at
    once, while `work` still runs."""
    task = asyncio.create_task(work)
    _running.add(task)
    task.add_done_callback(_running.discard)
    try:
        await asyncio.shield(task)
    except asyncio.CancelledError:
        await asyncio.wait({task})
        raise
