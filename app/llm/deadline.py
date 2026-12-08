"""One overall deadline per AI-backed request (#36, D17).

A request opens `overall_deadline(seconds)` around its AI work. Every AI call inside
it (the chat model chain, each Tavily call with its own timeout) runs `within_deadline()`,
which stops at the one instant the request must be done by, however many calls came
before: waits do not add up, and a slow provider cannot keep the developer longer
than `LLM_DEADLINE_SECONDS`. The expiry is a `TimeoutError`, so it takes the callers' usual
failure path (the reason is "timed out"). A call outside any deadline is unbounded here:
only its own timeout applies. The deadline lives in a context variable, so graph nodes
and parallel tasks see it.
"""

import asyncio
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from contextvars import ContextVar

DEFAULT_DEADLINE_SECONDS = 30.0  # step texts side by side fit with room (#184)

_expires_at: ContextVar[float | None] = ContextVar("llm_deadline_expires_at", default=None)


def _earliest(*instants: float | None) -> float | None:
    """The earliest of the instants that are set; None when none is."""
    return min((instant for instant in instants if instant is not None), default=None)


def _now() -> float:
    return asyncio.get_running_loop().time()


@asynccontextmanager
async def overall_deadline(seconds: float) -> AsyncGenerator[None]:
    """Sets the request's deadline instant (the earlier one inside another); only the
    `within_deadline` scopes enforce it."""
    token = _expires_at.set(_earliest(_expires_at.get(), _now() + seconds))
    try:
        yield
    finally:
        _expires_at.reset(token)


def time_left() -> float | None:
    """Seconds until the current deadline (negative once passed); None without one."""
    expires_at = _expires_at.get()
    return None if expires_at is None else expires_at - _now()


def within_deadline(call_timeout: float | None = None) -> asyncio.Timeout:
    """A scope that raises `TimeoutError` when the current deadline passes (none: never),
    or when `call_timeout` seconds have passed, whichever comes first."""
    own = None if call_timeout is None else _now() + call_timeout
    return asyncio.timeout_at(_earliest(_expires_at.get(), own))
