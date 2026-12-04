"""Progress rules: what a done step does to the skill profile, and what comes next. Pure."""

from collections.abc import Iterable
from dataclasses import dataclass
from typing import Protocol, Self

from app.domain.path import StepStatus
from app.domain.profile import Level


class HasStatus(Protocol):
    @property
    def status(self) -> StepStatus: ...


def raised_level(current: Level | None, target: Level) -> Level:
    """The level after a step to `target` is done: raised to it, never lowered."""
    if current is None or current.rank < target.rank:
        return target
    return current


def next_step[S: HasStatus](steps: Iterable[S]) -> S | None:
    """The first of `steps`, in path order, that is not done; None when all are."""
    return next((step for step in steps if step.status is StepStatus.PENDING), None)


def completed(status: StepStatus) -> StepStatus:
    """A step's status once the developer self-reports it: a done step stays as it is."""
    return StepStatus.DONE_SELF_REPORTED if status is StepStatus.PENDING else status


@dataclass(frozen=True, slots=True)
class Progress:
    """How many steps of a path are done, out of all of them."""

    done: int
    total: int

    @classmethod
    def of(cls, steps: Iterable[HasStatus]) -> Self:
        statuses = [step.status for step in steps]
        return cls(sum(status is not StepStatus.PENDING for status in statuses), len(statuses))

    @property
    def percent(self) -> int:
        """Done steps as a whole percentage; 0 for a path without steps."""
        return round(100 * self.done / self.total) if self.total else 0

    @property
    def complete(self) -> bool:
        """Every step is done; a path without steps has nothing to complete."""
        return self.total > 0 and self.done == self.total
