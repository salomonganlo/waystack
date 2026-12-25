"""Local or hosted: what each mode refuses to start with, and the host names it answers to."""

import re
from urllib.parse import unquote

from sqlalchemy.engine import make_url
from sqlalchemy.exc import ArgumentError

from app.config import AppMode, Settings
from app.domain.budget import DECIDED, Budget
from app.llm.prices import model_price

# Local mode answers only to these, on any port: `make dev`, and Docker's published port.
LOCAL_HOSTS = ("localhost", "127.0.0.1", "[::1]")

MIN_SESSION_SECRET_LENGTH = 32

# A full public name such as waystack.example.com: no wildcard, scheme, port or IP address.
_PUBLIC_NAME = re.compile(r"([a-z0-9]([a-z0-9-]*[a-z0-9])?\.)+[a-z][a-z0-9-]*[a-z0-9]", re.I)

# REMOVE WITH THE SIGN-IN PULL REQUEST (#260), once the profile picker is local only. Until
# then a hosted site would let anyone open any profile, so hosted mode never starts.
NO_ACCOUNTS_YET: tuple[str, ...] = (
    "APP_MODE cannot be hosted yet: accounts are not built, so anyone could open any profile",
)


# The roles, passwords and databases of compose.postgres.yaml (the default DATABASE_URL among
# them), which anyone can read in this repository.
_PUBLIC_LOCAL = re.compile(
    r"local-(developer|agent)|first-start-only|waystack_(dev|agent|scratch|test)"
)


class UnsafeConfiguration(Exception):
    """The app must not start like this. The message names settings, never their values."""

    def __init__(self, problems: list[str]) -> None:
        super().__init__(
            "\n- ".join(["Waystack refuses to start with this configuration:", *problems])
        )


def startup_problems(settings: Settings) -> list[str]:
    """Every reason not to start, one line each; empty when the configuration is safe."""
    if settings.app_mode is AppMode.HOSTED:
        return _hosted_problems(settings)
    if settings.allowed_hosts:  # a server whose APP_MODE was forgotten or misspelt
        return ["ALLOWED_HOSTS is only for the hosted site: set APP_MODE=hosted, or leave it empty"]
    return []


def check_startup(settings: Settings) -> None:
    """Raise `UnsafeConfiguration` naming every problem at once, if there is any."""
    if problems := startup_problems(settings):
        raise UnsafeConfiguration(problems)


def served_hosts(settings: Settings) -> tuple[str, ...]:
    """The only `Host` names the app answers to, on any port."""
    return settings.allowed_hosts if settings.app_mode is AppMode.HOSTED else LOCAL_HOSTS


def _hosted_problems(settings: Settings) -> list[str]:
    problems = [*NO_ACCOUNTS_YET]
    if not _is_own_postgres(settings.database_url):
        problems.append(
            "DATABASE_URL must be the site's own postgresql:// address: not SQLite, nor a role,"
            " password or database of the local server, which are public"
        )
    secret = settings.session_secret
    if secret is None or len(secret.get_secret_value().strip()) < MIN_SESSION_SECRET_LENGTH:
        problems.append(
            f"SESSION_SECRET must be set, to at least {MIN_SESSION_SECRET_LENGTH} random characters"
        )
    if not settings.session_https_only:
        problems.append("SESSION_HTTPS_ONLY must be true, so cookies travel over HTTPS only")
    if not settings.allowed_hosts or not all(map(_PUBLIC_NAME.fullmatch, settings.allowed_hosts)):
        problems.append(
            "ALLOWED_HOSTS must list the site's full names, e.g. waystack.example.com"
            " (no scheme, port, wildcard or IP address)"
        )
    if settings.langsmith_tracing:
        problems.append("LANGSMITH_TRACING must be off: traces hold what developers type")
    problems.extend(_budget_problems(settings.budget))
    if unpriced := [c.name for c in settings.model_choices if model_price(c) is None]:
        problems.append(
            f"LLM_MODEL and LLM_FALLBACKS name models without a price ({', '.join(unpriced)}):"
            " the budget would refuse every call to them (app/llm/prices.py)"
        )
    return problems


def _budget_problems(budget: Budget) -> list[str]:
    """What is wrong with the hosted budget; an amount that is not set is the decided one."""
    year, month, day = budget.site_year, budget.site_month, budget.site_day
    own_month, own_day = budget.developer_month, budget.developer_day
    if year is None or month is None or day is None or own_month is None or own_day is None:
        return ["SITE_BUDGET_* and AI_ALLOWANCE_* must all have an amount"]
    problems: list[str] = []
    for name, amount, decided in (
        ("SITE_BUDGET_YEAR_USD", year, DECIDED.site_year),
        ("SITE_BUDGET_MONTH_USD", month, DECIDED.site_month),
        ("SITE_BUDGET_DAY_USD", day, DECIDED.site_day),
    ):
        if decided is not None and amount > decided:
            problems.append(f"{name} must be at most {decided}, the decided amount (ADR 0005)")
    if not day <= month <= year:
        problems.append("SITE_BUDGET_DAY_USD, _MONTH_USD and _YEAR_USD must not go down")
    if own_day > own_month:
        problems.append("AI_ALLOWANCE_DAY_USD must not be more than AI_ALLOWANCE_MONTH_USD")
    if own_day > day or own_month > month:
        problems.append("AI_ALLOWANCE_* must not be more than SITE_BUDGET_* of the same period")
    return problems


def is_public_local(value: str) -> bool:
    """Whether `value` holds a role, password or database of the local server."""
    return _PUBLIC_LOCAL.search(value) is not None


def _is_own_postgres(database_url: str) -> bool:
    """Whether this is a Postgres address with nothing of the local server in it. Its parts are
    read decoded; the query string can name the role, the password and the database too."""
    try:
        url = make_url(database_url)
        if url.get_backend_name() != "postgresql":
            return False
    except (ArgumentError, ValueError):  # ValueError: a port that is not a number
        return False
    given = [url.username, url.password, unquote(url.database or "")]
    given += [value for values in url.normalized_query.values() for value in values]
    return not any(is_public_local(str(part or "")) for part in given)
