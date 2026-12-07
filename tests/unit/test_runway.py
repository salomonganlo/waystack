"""The runway date math of the planning core: duration → date, buffers, the learning
deadline, and where a path crosses it."""

from datetime import date, timedelta

import pytest

from app.domain.product_needs import Purpose, priority_source
from app.domain.profile import GoalType, Level
from app.domain.runway import (
    DeadlineLine,
    PathStep,
    deadline_line,
    default_buffer_weeks,
    learning_deadline,
    parse_runway,
)

TODAY = date(2026, 12, 7)


@pytest.mark.parametrize(
    ("text", "end"),
    [
        ("6 months", TODAY + timedelta(days=180)),
        ("1 month", TODAY + timedelta(days=30)),
        ("  10 Weeks ", TODAY + timedelta(weeks=10)),
        ("1 week", TODAY + timedelta(weeks=1)),
    ],
)
def test_a_duration_becomes_a_date(text: str, end: date) -> None:
    assert parse_runway(text, TODAY) == end


@pytest.mark.parametrize("text", ["", "soon", "6", "0 months", "-2 weeks", "7 years", "61 months"])
def test_an_unusable_duration_is_refused(text: str) -> None:
    with pytest.raises(ValueError, match="duration"):
        parse_runway(text, TODAY)


@pytest.mark.parametrize(
    ("goal_type", "purpose", "weeks"),
    [
        (GoalType.ROLE, None, 8),
        (GoalType.PROJECT, None, 4),
        (GoalType.NEW_STACK, None, 8),  # not answered: a job, as before the question
        (GoalType.NEW_STACK, Purpose.JOB, 8),
        (GoalType.NEW_STACK, Purpose.BUILD, 4),
        (GoalType.ROLE, Purpose.BUILD, 8),  # only a new stack asks
    ],
)
def test_buffer_defaults_follow_the_priority_source(
    goal_type: GoalType, purpose: Purpose | None, weeks: int
) -> None:
    assert default_buffer_weeks(priority_source(goal_type, purpose)) == weeks


def test_the_learning_deadline_is_the_runway_end_minus_the_buffer() -> None:
    runway_end = TODAY + timedelta(days=180)
    assert learning_deadline(runway_end, 8, None) == runway_end - timedelta(weeks=8)
    assert learning_deadline(runway_end, 8, date(2027, 1, 1)) == runway_end - timedelta(weeks=8)


def test_without_a_runway_the_learning_deadline_is_the_target_date() -> None:
    assert learning_deadline(None, 8, date(2027, 1, 1)) == date(2027, 1, 1)
    assert learning_deadline(None, 8, None) is None


def hours(*values: int) -> list[PathStep]:
    """Steps of a given number of hours, at the lowest level (no lower level to offer)."""
    return [PathStep(hours=value, current=None, target=Level.BEGINNER) for value in values]


def test_a_path_that_fits_has_no_late_step_and_no_shortfall() -> None:
    line = deadline_line(hours(20, 20), 10, TODAY, TODAY + timedelta(weeks=4))
    assert line == DeadlineLine(first_late=None, shortfall=None)


def test_steps_ending_after_the_deadline_are_late_and_the_hours_that_fit_are_given() -> None:
    # 20 + 20 + 30 hours at 10 h/week: steps end in week 2, 4, 7; deadline in 5 weeks.
    line = deadline_line(hours(20, 20, 30), 10, TODAY, TODAY + timedelta(weeks=5))
    assert line.first_late == 2  # index of the first late step
    assert line.shortfall is not None
    assert line.shortfall.hours_per_week == 14  # ceil(70 / 5)


def test_a_step_ending_exactly_on_the_deadline_is_on_time() -> None:
    line = deadline_line(hours(20, 20), 10, TODAY, TODAY + timedelta(weeks=4))
    assert line.first_late is None


def test_a_deadline_under_a_week_away_has_no_hours_that_fit() -> None:
    line = deadline_line(hours(20), 10, TODAY, TODAY + timedelta(days=3))
    assert line.first_late == 0
    assert line.shortfall is not None
    assert line.shortfall.hours_per_week is None


def test_a_lower_level_for_the_late_steps_is_offered_when_it_would_fit() -> None:
    steps = [
        PathStep(hours=20, current=None, target=Level.BEGINNER),
        PathStep(hours=20, current=Level.BEGINNER, target=Level.INTERMEDIATE),
        PathStep(hours=30, current=Level.BEGINNER, target=Level.ADVANCED),
    ]
    # Steps end in weeks 2, 4, 7 at 10 h/week; deadline in 6 weeks, so only step 3 is late.
    # One level down on it (Advanced → Intermediate): 20 + 20 + 20 hours, done in week 6.
    line = deadline_line(steps, 10, TODAY, TODAY + timedelta(weeks=6))
    assert line.first_late == 2
    assert line.shortfall is not None
    assert line.shortfall.lower_level_fits is True


def test_a_lower_level_is_not_offered_when_it_would_not_fit() -> None:
    steps = [PathStep(hours=140, current=None, target=Level.EXPERT)]  # Advanced is still 70 h
    line = deadline_line(steps, 10, TODAY, TODAY + timedelta(weeks=1))
    assert line.shortfall is not None
    assert line.shortfall.lower_level_fits is False


def test_hours_a_week_above_the_most_a_roadmap_accepts_are_not_offered() -> None:
    # 130 hours in 2 weeks would be 65 h/week; roadmaps take 60 at most.
    line = deadline_line(hours(130), 10, TODAY, TODAY + timedelta(weeks=2))
    assert line.shortfall is not None
    assert line.shortfall.hours_per_week is None


def test_the_most_hours_a_week_that_a_roadmap_accepts_are_still_offered() -> None:
    line = deadline_line(hours(120), 10, TODAY, TODAY + timedelta(weeks=2))
    assert line.shortfall is not None
    assert line.shortfall.hours_per_week == 60
