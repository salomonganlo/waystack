"""The budget for paid AI and search calls (ADR 0005): the site budget and each developer's AI
allowance, in calendar periods of UTC with nothing carried over, and how often one developer
may ask. Pure: no I/O."""

from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from enum import StrEnum


class CallStatus(StrEnum):
    """Where a paid call stands. Until it is heard of, its highest cost counts as spent."""

    RESERVED = "reserved"  # about to be made, or under way
    ANSWERED = "answered"
    REJECTED = "rejected"  # turned down before any work: it cost nothing
    UNCERTAIN = "uncertain"  # it may have been billed, so its highest cost stands


class Period(StrEnum):
    DAY = "day"
    MONTH = "month"
    YEAR = "year"

    def start(self, now: datetime) -> datetime:
        """The first instant, in UTC, of the period that `now` is in."""
        today = now.astimezone(UTC).date()
        match self:
            case Period.DAY:
                first = today
            case Period.MONTH:
                first = today.replace(day=1)
            case Period.YEAR:
                first = today.replace(month=1, day=1)
        return datetime(first.year, first.month, first.day, tzinfo=UTC)

    def next_start(self, now: datetime) -> date:
        """The day on which the next period begins."""
        longest = {Period.DAY: 1, Period.MONTH: 31, Period.YEAR: 366}[self]
        return self.start(self.start(now) + timedelta(days=longest)).date()


def in_dollars(amount: Decimal) -> str:
    """With two decimals, or as many as the amount needs."""
    cents = f"{amount:.2f}"
    return cents if Decimal(cents) == amount else f"{amount.normalize():f}"


@dataclass(frozen=True, slots=True)
class SpendingLimit:
    """The most that may be spent in one period, by the whole site or by one developer."""

    period: Period
    most: Decimal  # US dollars
    per_developer: bool = False

    def percent(self, spent: Decimal) -> int:
        """How much of the limit is spent, rounded down: 100 only once all of it is."""
        return int(spent * 100 / self.most)

    def used_up(self, now: datetime) -> str:
        """Why a call that would pass the limit is not made, as the notice's reason. It can be
        read on a later day, since a path keeps it: it names the date."""
        whose = "your AI allowance" if self.per_developer else "Waystack's AI budget"
        this = "today" if self.period is Period.DAY else f"this {self.period}"
        resets = self.period.next_start(now)
        return f"{whose} for {this} is used up; it resets on {resets.day} {resets:%B} (UTC)"


@dataclass(frozen=True, slots=True)
class AllowanceUse:
    """How much of their AI allowance a developer has used in the current period."""

    period: Period
    percent: int  # 0 to 100
    resets_on: date  # UTC


WARN_AT = (50, 80, 100)  # percent of a site limit at which the owner is warned


@dataclass(frozen=True, slots=True)
class SiteWarning:
    """The site has spent this much of its budget for one period, for the first time in it and
    with this amount as the limit."""

    period: Period
    since: date  # the first day of the period, UTC
    most: Decimal  # the limit, in US dollars
    percent: int  # one of `WARN_AT`

    @property
    def text(self) -> str:
        """The same words each time: numbers of ours only, so error reporting may send it."""
        if self.percent == 100:
            return (
                f"AI calls are refused: the site's AI budget for the {self.period} is reached,"
                " with the calls under way at their highest cost; some may fit again once those end"
            )
        return f"The site has used {self.percent}% of its AI budget for the {self.period}"


@dataclass(frozen=True, slots=True)
class RequestLimit:
    """The most AI requests one developer may make in `RATE_WINDOW`; with a `kind`, the most
    that make this kind of call. One request (a click, a page's own request) makes many calls."""

    most: int
    kind: str | None = None


RATE_WINDOW = timedelta(minutes=1)
# Making one roadmap takes up to five requests: questions, goal, market, and the path's text
# before and after the market re-orders it. A market check is the expensive one: up to 14 searches.
REQUEST_LIMITS = (RequestLimit(10), RequestLimit(2, kind="search_posts"))

TOO_MANY_REQUESTS = "too many AI requests in a short time; try again in a minute"
UNKNOWN_PRICE = "the price of this AI service is not known, so the AI budget cannot cover it"
UNCHECKED = "the AI budget could not be checked"


@dataclass(frozen=True, slots=True)
class Budget:
    """The limits in US dollars; None: no such limit."""

    site_year: Decimal | None = None
    site_month: Decimal | None = None
    site_day: Decimal | None = None
    developer_month: Decimal | None = None
    developer_day: Decimal | None = None

    @property
    def limits(self) -> tuple[SpendingLimit, ...]:
        """The limits that are set, in the order to check them: a developer's own first, and
        the one that resets last first, so that the reason names when AI is really back."""
        return tuple(self._limits())

    def _limits(self) -> Iterator[SpendingLimit]:
        for period, most, per_developer in (
            (Period.MONTH, self.developer_month, True),
            (Period.DAY, self.developer_day, True),
            (Period.YEAR, self.site_year, False),
            (Period.MONTH, self.site_month, False),
            (Period.DAY, self.site_day, False),
        ):
            if most is not None:
                yield SpendingLimit(period, most, per_developer)

    @property
    def request_limits(self) -> tuple[RequestLimit, ...]:
        """How often one developer may ask: limited only where they have an allowance."""
        has_allowance = any(limit.per_developer for limit in self.limits)
        return REQUEST_LIMITS if has_allowance else ()


DECIDED = Budget(
    site_year=Decimal(80),
    site_month=Decimal(8),
    site_day=Decimal("0.80"),
    developer_month=Decimal("0.35"),
    developer_day=Decimal("0.20"),
)
"""The hosted site's budget (ADR 0005)."""
