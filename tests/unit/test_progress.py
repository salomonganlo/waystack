"""Progress rules: level raise, next step, completion and the done / total count."""

from dataclasses import dataclass

import pytest

from app.domain.path import StepStatus
from app.domain.profile import Level
from app.domain.progress import Progress, completed, next_step, raised_level


@pytest.mark.parametrize(
    ("current", "target", "raised"),
    [
        (None, Level.BEGINNER, Level.BEGINNER),
        (Level.BEGINNER, Level.INTERMEDIATE, Level.INTERMEDIATE),
        (Level.INTERMEDIATE, Level.INTERMEDIATE, Level.INTERMEDIATE),
        (Level.EXPERT, Level.INTERMEDIATE, Level.EXPERT),
        (Level.ADVANCED, Level.BEGINNER, Level.ADVANCED),
    ],
)
def test_a_done_step_raises_the_level_to_its_target_and_never_lowers_it(
    current: Level | None, target: Level, raised: Level
) -> None:
    assert raised_level(current, target) is raised


@dataclass
class FakeStep:
    name: str
    status: StepStatus = StepStatus.PENDING


DONE, SELF = StepStatus.DONE, StepStatus.DONE_SELF_REPORTED


@pytest.mark.parametrize(
    ("statuses", "expected"),
    [
        ((), None),
        ((StepStatus.PENDING, StepStatus.PENDING), "1"),
        ((SELF, StepStatus.PENDING, StepStatus.PENDING), "2"),
        ((DONE, StepStatus.PENDING, SELF, StepStatus.PENDING), "2"),  # first not done, in order
        ((StepStatus.PENDING, DONE), "1"),  # a later done step does not skip an earlier one
        ((DONE, SELF), None),
    ],
)
def test_the_next_step_is_the_first_step_not_done(
    statuses: tuple[StepStatus, ...], expected: str | None
) -> None:
    steps = [FakeStep(str(position), status) for position, status in enumerate(statuses, start=1)]

    found = next_step(steps)

    assert (found.name if found else None) == expected


@pytest.mark.parametrize(
    ("status", "how", "after"),
    [
        (StepStatus.PENDING, SELF, SELF),
        (SELF, SELF, SELF),
        (DONE, SELF, DONE),
        (StepStatus.PENDING, DONE, DONE),
        (SELF, DONE, SELF),
        (DONE, DONE, DONE),
    ],
)
def test_completing_a_step_marks_it_once_and_leaves_a_done_step_as_it_is(
    status: StepStatus, how: StepStatus, after: StepStatus
) -> None:
    assert completed(status, how) is after
    assert completed(completed(status, how), how) is after


@pytest.mark.parametrize(
    ("statuses", "done", "total", "percent", "complete"),
    [
        ((), 0, 0, 0, False),
        ((StepStatus.PENDING, StepStatus.PENDING, StepStatus.PENDING), 0, 3, 0, False),
        ((SELF, DONE, StepStatus.PENDING), 2, 3, 67, False),
        ((SELF, DONE), 2, 2, 100, True),
    ],
)
def test_progress_counts_the_done_steps_of_the_path(
    statuses: tuple[StepStatus, ...], done: int, total: int, percent: int, complete: bool
) -> None:
    progress = Progress.of([FakeStep(str(i), status) for i, status in enumerate(statuses)])

    assert (progress.done, progress.total) == (done, total)
    assert progress.percent == percent
    assert progress.complete is complete
