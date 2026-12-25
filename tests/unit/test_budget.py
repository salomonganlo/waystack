"""The budget's rules (ADR 0005): calendar periods in UTC, and what a refusal says."""

from datetime import UTC, date, datetime, timedelta, timezone
from decimal import Decimal

import pytest

from app.config import AppMode
from app.domain.budget import DECIDED, REQUEST_LIMITS, Budget, Period, SpendingLimit, in_dollars
from tests.conftest import isolated_settings

NEW_YEARS_EVE = datetime(2026, 12, 31, 23, 59, 59, tzinfo=UTC)


@pytest.mark.parametrize(
    ("period", "now", "start", "next_start"),
    [
        (Period.DAY, NEW_YEARS_EVE, date(2026, 12, 31), date(2027, 1, 1)),
        (Period.MONTH, NEW_YEARS_EVE, date(2026, 12, 1), date(2027, 1, 1)),
        (Period.YEAR, NEW_YEARS_EVE, date(2026, 1, 1), date(2027, 1, 1)),
        (Period.MONTH, datetime(2027, 1, 31, tzinfo=UTC), date(2027, 1, 1), date(2027, 2, 1)),
        (Period.MONTH, datetime(2027, 2, 1, tzinfo=UTC), date(2027, 2, 1), date(2027, 3, 1)),
        (Period.YEAR, datetime(2028, 6, 1, tzinfo=UTC), date(2028, 1, 1), date(2029, 1, 1)),
        # Already January where the server's clock is, still December in UTC.
        (
            Period.DAY,
            datetime(2027, 1, 1, 0, 30, tzinfo=timezone(timedelta(hours=1))),
            date(2026, 12, 31),
            date(2027, 1, 1),
        ),
    ],
)
def test_a_period_is_a_calendar_one_in_utc(
    period: Period, now: datetime, start: date, next_start: date
) -> None:
    assert period.start(now) == datetime(start.year, start.month, start.day, tzinfo=UTC)
    assert period.next_start(now) == next_start


@pytest.mark.parametrize(
    ("limit", "reason"),
    [
        (
            SpendingLimit(Period.DAY, Decimal(1), per_developer=True),
            "your AI allowance for today is used up; it resets on 26 December (UTC)",
        ),
        (
            SpendingLimit(Period.MONTH, Decimal(1), per_developer=True),
            "your AI allowance for this month is used up; it resets on 1 January (UTC)",
        ),
        (
            SpendingLimit(Period.YEAR, Decimal(1)),
            "Waystack's AI budget for this year is used up; it resets on 1 January (UTC)",
        ),
    ],
)
def test_a_refusal_names_the_limit_and_the_day_it_resets(limit: SpendingLimit, reason: str) -> None:
    assert limit.used_up(datetime(2026, 12, 25, 12, tzinfo=UTC)) == reason


def test_local_mode_has_no_limit_unless_one_is_set() -> None:
    assert isolated_settings().budget == Budget()
    assert Budget().limits == Budget().request_limits == ()

    site_only = isolated_settings(site_budget_day_usd="0.5").budget
    assert site_only == Budget(site_day=Decimal("0.5"))
    assert site_only.request_limits == ()
    assert isolated_settings(ai_allowance_day_usd="0.1").budget.request_limits == REQUEST_LIMITS


def test_hosted_mode_starts_with_the_decided_amounts() -> None:
    budget = isolated_settings(app_mode=AppMode.HOSTED).budget

    assert budget == DECIDED
    assert [limit.most for limit in budget.limits] == [
        Decimal(amount) for amount in ("0.35", "0.20", "80", "8", "0.80")
    ]
    lower = isolated_settings(app_mode=AppMode.HOSTED, site_budget_day_usd="0.5").budget
    assert (lower.site_day, lower.site_month) == (Decimal("0.5"), Decimal(8))


@pytest.mark.parametrize(
    ("amount", "shown"),
    [("0.8", "0.80"), ("80", "80.00"), ("0.125", "0.125"), ("0.000001", "0.000001")],
)
def test_an_amount_shows_enough_digits(amount: str, shown: str) -> None:
    assert in_dollars(Decimal(amount)) == shown
