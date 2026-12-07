"""Planning core, runway rules: a duration becomes a date, the learning deadline follows
from it, and a path is split at the deadline. Pure: no I/O.

The runway is only ever used here, as date math; it is never sent anywhere (D28).
"""

import math
import re
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, timedelta

from app.domain.path import MAX_HOURS_PER_WEEK, estimate_hours, weeks_for
from app.domain.profile import GoalType, Level

MAX_RUNWAY_MONTHS = 60
DAYS_PER_MONTH = 30
DEFAULT_BUFFER_WEEKS = {GoalType.ROLE: 8, GoalType.PROJECT: 4, GoalType.NEW_STACK: 8}
"""Job-search buffer (role) or launch buffer (project). A new stack counts as job-seeking
until its own "job, or build?" question exists."""
MAX_BUFFER_WEEKS = 52

_DURATION = re.compile(r"(\d+)\s*(week|month)s?")


def parse_runway(text: str, today: date) -> date:
    """The runway's end date for a duration such as "6 months" or "10 weeks"; a month is
    30 days. Raises `ValueError` for anything else, or for more than five years."""
    match = _DURATION.fullmatch(text.strip().lower())
    if match is None:
        raise ValueError("Enter a duration such as 6 months or 10 weeks.")
    count, unit = int(match[1]), match[2]
    days = count * (7 if unit == "week" else DAYS_PER_MONTH)
    if not 0 < days <= MAX_RUNWAY_MONTHS * DAYS_PER_MONTH:
        raise ValueError("Enter a duration such as 6 months or 10 weeks (up to 5 years).")
    return today + timedelta(days=days)


def default_buffer_weeks(goal_type: GoalType) -> int:
    return DEFAULT_BUFFER_WEEKS[goal_type]


def learning_deadline(
    runway_end: date | None, buffer_weeks: int, target_date: date | None
) -> date | None:
    """The runway's end minus the buffer; without a runway, the roadmap's own target date."""
    if runway_end is None:
        return target_date
    return runway_end - timedelta(weeks=buffer_weeks)


@dataclass(frozen=True, slots=True)
class PathStep:
    """What the deadline needs of a step: its hours and its levels."""

    hours: int
    current: Level | None
    target: Level


@dataclass(frozen=True, slots=True)
class Shortfall:
    """What would close the gap to the deadline: `hours_per_week` (None when the deadline
    is under a week away or the hours would exceed what a roadmap accepts), or one level
    less on the late steps if that would fit."""

    hours_per_week: int | None
    lower_level_fits: bool


@dataclass(frozen=True, slots=True)
class DeadlineLine:
    """Where the path crosses the learning deadline: the index of the first step that
    ends after it (None when the path fits) and the shortfall (None when it fits)."""

    first_late: int | None
    shortfall: Shortfall | None


def _ends_by(deadline: date, today: date, hours: int, hours_per_week: int) -> bool:
    return today + timedelta(weeks=weeks_for(hours, hours_per_week)) <= deadline


def _one_level_down(step: PathStep) -> int:
    if step.target is Level.BEGINNER:
        return step.hours
    lower = list(Level)[step.target.rank - 1]
    return estimate_hours(step.current, lower)


def deadline_line(
    steps: Sequence[PathStep], hours_per_week: int, today: date, deadline: date
) -> DeadlineLine:
    """Split `steps` (the remaining ones, in path order) at `deadline`.

    A step is late when the hours up to and including it, at `hours_per_week`, end after
    the deadline. Nothing is removed or reordered.
    """
    cumulative = 0
    first_late: int | None = None
    for index, step in enumerate(steps):
        cumulative += step.hours
        if not _ends_by(deadline, today, cumulative, hours_per_week):
            first_late = index
            break
    if first_late is None:
        return DeadlineLine(None, None)
    total = sum(step.hours for step in steps)
    weeks_left = (deadline - today).days // 7
    per_week = math.ceil(total / weeks_left) if weeks_left >= 1 else None
    if per_week is not None and per_week > MAX_HOURS_PER_WEEK:
        per_week = None
    lowered = sum(step.hours for step in steps[:first_late]) + sum(
        _one_level_down(step) for step in steps[first_late:]
    )
    fits = _ends_by(deadline, today, lowered, hours_per_week)
    return DeadlineLine(first_late, Shortfall(per_week, fits))
