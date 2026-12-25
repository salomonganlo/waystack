"""Who an AI-backed request asks for, so that its paid calls count against that developer's AI
allowance (ADR 0005).

The dependencies that give a request its chat models name the developer with `ask_for`. It
lives in a context variable, like the overall deadline (D17): graph nodes and parallel tasks
see it, and another request never does. Calls made without one count for the site only.
"""

from contextvars import ContextVar
from dataclasses import dataclass, field
from uuid import UUID, uuid4


@dataclass(slots=True)
class AIRequest:
    """One developer's AI-backed request, and what became of its paid calls."""

    developer_id: int
    id: UUID = field(default_factory=uuid4)
    allowed: int = 0
    refused: int = 0

    @property
    def paid_nothing(self) -> bool:
        """The budget refused every paid call that the request wanted to make."""
        return self.refused > 0 and self.allowed == 0


_current: ContextVar[AIRequest | None] = ContextVar("ai_request", default=None)


def ask_for(developer_id: int) -> None:
    """From here on, the paid calls of this request are this developer's. Call it on the event
    loop, in the request's own task: a thread has only a copy of the context."""
    _current.set(AIRequest(developer_id))


def current_request() -> AIRequest | None:
    return _current.get()
