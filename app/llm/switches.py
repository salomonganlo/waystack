"""The model switches of one request (#98, D25): which model answered instead of the first.

A request opens `switch_scope()`; `ChatModels.ask` records a switch in it and the
answer's `model_switch` reads `recorded_switches()`. The list lives in a context variable, like the
overall deadline (D17), so it cannot be shared across requests: a call outside any scope
(the app-level `ChatModels` used directly) records nothing, and a later request starts empty.
The scope shares one list with the request's threadpool work, which runs in a copy of the
context.
"""

from collections.abc import Generator
from contextlib import contextmanager
from contextvars import ContextVar

from starlette.types import ASGIApp, Receive, Scope, Send

from app.llm.failures import ModelSwitch

_switches: ContextVar[list[ModelSwitch] | None] = ContextVar("llm_model_switches", default=None)


@contextmanager
def switch_scope() -> Generator[None]:
    """Opens one request's model switches, empty."""
    token = _switches.set([])
    try:
        yield
    finally:
        _switches.reset(token)


def record_switch(switch: ModelSwitch) -> None:
    """Adds `switch` to the current request's; outside a request scope, nothing."""
    switches = _switches.get()
    if switches is not None:
        switches.append(switch)


def recorded_switches() -> list[ModelSwitch]:
    """The current request's model switches (none outside a request scope)."""
    return list(_switches.get() or [])


class SwitchScopeMiddleware:
    """Pure ASGI middleware: every request runs in its own `switch_scope()`."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        with switch_scope():
            await self.app(scope, receive, send)
