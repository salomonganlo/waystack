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

_expires_at: ContextVar[float | None] = ContextVar("llm_deadline_expires_at", default=None)


@asynccontextmanager
async def overall_deadline(seconds: float) -> AsyncGenerator[None]:
    """Everything awaited inside must finish within `seconds` from now (event-loop time).
    Inside another deadline, the earlier of the two holds."""
    expires_at = asyncio.get_running_loop().time() + seconds
    outer = _expires_at.get()
    token = _expires_at.set(expires_at if outer is None else min(outer, expires_at))
    try:
        yield
    finally:
        _expires_at.reset(token)


def within_deadline(call_timeout: float | None = None) -> asyncio.Timeout:
    """A scope that raises `TimeoutError` when the current deadline passes (none: never),
    or when `call_timeout` seconds have passed, whichever comes first."""
    limits = [_expires_at.get()]
    if call_timeout is not None:
        limits.append(asyncio.get_running_loop().time() + call_timeout)
    return asyncio.timeout_at(min((limit for limit in limits if limit is not None), default=None))
