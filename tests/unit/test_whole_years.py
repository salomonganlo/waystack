"""The whole-years rule: any time on a skill counts as a year; partial years are dropped."""

import pytest

from app.domain.profile import whole_years


@pytest.mark.parametrize(
    ("value", "years"),
    [(0, 0), (0.5, 1), (0.9, 1), (1, 1), (1.5, 1), (2.9, 2), (50, 50)],
)
def test_whole_years_keeps_zero_lifts_under_one_and_drops_partial_years(
    value: float, years: int
) -> None:
    assert whole_years(value) == years
    assert isinstance(whole_years(value), int)
