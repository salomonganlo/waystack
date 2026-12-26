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
from app.domain.product_needs import PrioritySource
from app.domain.profile import Level
from app.domain.safe_input import whole_number

MAX_RUNWAY_MONTHS = 60
DAYS_PER_MONTH = 30
DEFAULT_BUFFER_WEEKS = {PrioritySource.MARKET_DEMAND: 8, PrioritySource.PRODUCT_NEEDS: 4}
"""Job-search buffer (a job: market demand) or launch buffer (building: product needs)."""
MAX_BUFFER_WEEKS = 52

_DURATION = re.compile(r"([0-9]+)\s*(week|month)s?")


def parse_runway(text: str, today: date) -> date:
    """The runway's end date for a duration such as "6 months" or "10 weeks"; a month is
    30 days. Raises `ValueError` for anything else, or for more than five years."""
    match = _DURATION.fullmatch(text.strip().lower())
    if match is None:
        raise ValueError("Enter a duration such as 6 months or 10 weeks.")
    most = MAX_RUNWAY_MONTHS * DAYS_PER_MONTH
    count = whole_number(match[1], most=most) or 0
    days = count * (7 if match[2] == "week" else DAYS_PER_MONTH)
    if not 0 < days <= most:
        raise ValueError("Enter a duration such as 6 months or 10 weeks (up to 5 years).")
    return today + timedelta(days=days)


def default_buffer_weeks(source: PrioritySource) -> int:
    return DEFAULT_BUFFER_WEEKS[source]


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


STALE_AFTER_DAYS = 30
"""A runway set longer ago than this is asked about again (#131): its end never moves."""


def _duration_words(days: int) -> str:
    """`days` in the unit the form takes: months of 30 days, else weeks, else days."""
    if days % DAYS_PER_MONTH == 0:
        count, unit = days // DAYS_PER_MONTH, "month"
    elif days % 7 == 0:
        count, unit = days // 7, "week"
    else:
        count, unit = days, "day"
    return f"{count} {unit}{'' if count == 1 else 's'}"


@dataclass(frozen=True, slots=True)
class RunwayStatus:
    """A stored runway seen from `today`: when it was set, its duration in words (None when
    it ends by the day it was set, so there is nothing to start again), whether it is older
    than `STALE_AFTER_DAYS` (`stale`) and whether its end is behind (`passed`)."""

    set_on: date
    end: date
    duration: str | None
    stale: bool
    passed: bool


def runway_status(set_on: date, end: date, today: date) -> RunwayStatus:
    days = (end - set_on).days
    return RunwayStatus(
        set_on,
        end,
        _duration_words(days) if days > 0 else None,
        (today - set_on).days > STALE_AFTER_DAYS,
        end < today,
    )


def refreshed_runway_end(set_on: date, end: date, today: date) -> date:
    """The end of the same runway duration started again from `today`."""
    return today + (end - set_on)
