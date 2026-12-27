"""Local or hosted: what each mode refuses to start with, the host names it answers to, and the
headers of the hosted site."""

import re
from collections.abc import Mapping
from urllib.parse import unquote, urlsplit

from sqlalchemy.engine import make_url
from sqlalchemy.exc import ArgumentError
from starlette.datastructures import MutableHeaders
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.auth.logto import ISSUER_PATH
from app.config import TAVILY_API, AppMode, Settings
from app.domain.budget import DECIDED, Budget
from app.llm.prices import model_price
from app.website import ASSETS_PATH

# Local mode answers only to these, on any port: `make dev`, and Docker's published port.
LOCAL_HOSTS = ("localhost", "127.0.0.1", "[::1]")

HOSTED_ONLY = (
    "allowed_hosts",
    "public_url",
    "oidc_issuer",
    "oidc_client_id",
    "oidc_client_secret",
    "mcp_public_url",
    "logto_management_app_id",
    "logto_management_app_secret",
)

MIN_SESSION_SECRET_LENGTH = 32

MCP_PATH = "/mcp"

# A full public name such as waystack.example.com: no wildcard, scheme, port or IP address.
_PUBLIC_NAME = re.compile(r"([a-z0-9]([a-z0-9-]*[a-z0-9])?\.)+[a-z][a-z0-9-]*[a-z0-9]", re.I)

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


class NeverStoredMiddleware:
    """On the hosted site, tell browsers and proxies to keep no page or API answer: after a
    sign-out, the Back button must not show the developer's pages again. Plain ASGI; the
    stylesheets and scripts under /static, and the website's own, may be kept."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or scope["path"].startswith(("/static/", f"{ASSETS_PATH}/")):
            await self.app(scope, receive, send)
            return

        async def send_unstored(message: Message) -> None:
            if message["type"] == "http.response.start":
                MutableHeaders(scope=message)["Cache-Control"] = "no-store"
            await send(message)

        await self.app(scope, receive, send_unstored)


def security_headers(sign_in_address: str, public_url: str) -> dict[str, str]:
    """What tells browsers to load nothing but the site's own files and to show the site inside
    no other. The pages have no inline script or `<style>`, only the bars' `style="width: …"`.
    Signing out posts a form that is redirected to the sign-in service and back, and Chrome
    holds redirects to `form-action` too."""
    parts = urlsplit(sign_in_address)
    policy = (
        "default-src 'self'",
        "style-src-attr 'unsafe-inline'",
        "img-src 'self' data:",
        "object-src 'none'",
        "base-uri 'none'",
        f"form-action 'self' {public_url} {parts.scheme}://{parts.netloc}",
        "frame-ancestors 'none'",
    )
    return {
        "Content-Security-Policy": "; ".join(policy),
        # Two years, for this very name: the domain's other names are not ours to decide on.
        "Strict-Transport-Security": "max-age=63072000",
        "X-Content-Type-Options": "nosniff",
        "X-Frame-Options": "DENY",
        "Referrer-Policy": "strict-origin-when-cross-origin",
        "Permissions-Policy": "camera=(), geolocation=(), microphone=(), payment=(), usb=()",
        "Cross-Origin-Opener-Policy": "same-origin",
    }


class SecurityHeadersMiddleware:
    """Puts the same headers on every answer of the hosted site: pages, API, files and refusals.
    Only the bare "Internal Server Error" of a crash, made outside all middleware, has none."""

    def __init__(self, app: ASGIApp, headers: Mapping[str, str]) -> None:
        self.app = app
        self.headers = headers

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        async def send_secured(message: Message) -> None:
            if message["type"] == "http.response.start":
                MutableHeaders(scope=message).update(self.headers)
            await send(message)

        await self.app(scope, receive, send_secured)


def startup_problems(settings: Settings) -> list[str]:
    """Every reason not to start, one line each; empty when the configuration is safe."""
    if settings.app_mode is AppMode.HOSTED:
        return _hosted_problems(settings)
    # Set on a server whose APP_MODE was forgotten or misspelt.
    return [
        f"{name.upper()} is only for the hosted site: set APP_MODE=hosted, or leave it empty"
        for name in HOSTED_ONLY
        if getattr(settings, name)
    ]


def check_startup(settings: Settings) -> None:
    """Raise `UnsafeConfiguration` naming every problem at once, if there is any."""
    if problems := startup_problems(settings):
        raise UnsafeConfiguration(problems)


def check_mcp_startup(settings: Settings) -> None:
    """The same for the hosted MCP process, which needs fewer settings than the website: it holds
    no secret but the database's."""
    problems: list[str] = []
    if settings.app_mode is not AppMode.HOSTED:
        problems.append(
            "APP_MODE must be hosted: on your own machine, run `python -m app.mcp` instead"
        )
    problems.extend(_database_problems(settings))
    problems.extend(_issuer_problems(settings))
    address = settings.mcp_public_url or ""
    # In lower case: tokens name this address, and are compared with it letter by letter.
    if (
        not _is_public_https(address)
        or urlsplit(address).path != MCP_PATH
        or address != address.lower()
    ):
        problems.append(
            "MCP_PUBLIC_URL must be https://, a full name and /mcp, in lower case and with"
            " nothing after it, e.g. https://api.waystack.example.com/mcp"
        )
    if problems:
        raise UnsafeConfiguration(problems)


def served_hosts(settings: Settings) -> tuple[str, ...]:
    """The only `Host` names the app answers to, on any port."""
    return settings.allowed_hosts if settings.app_mode is AppMode.HOSTED else LOCAL_HOSTS


def _hosted_problems(settings: Settings) -> list[str]:
    problems = _database_problems(settings)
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
    if settings.public_url not in {f"https://{host}" for host in settings.allowed_hosts}:
        problems.append(
            "PUBLIC_URL must be https:// and one of ALLOWED_HOSTS, with nothing after it,"
            " e.g. https://waystack.example.com"
        )
    problems.extend(_sign_in_problems(settings))
    if settings.langsmith_tracing:
        problems.append("LANGSMITH_TRACING must be off: traces hold what developers type")
    if settings.tavily_api_url != TAVILY_API:
        problems.append(f"TAVILY_API_URL must be left empty, or {TAVILY_API}")
    problems.extend(_budget_problems(settings.budget))
    if unpriced := [c.name for c in settings.model_choices if model_price(c) is None]:
        problems.append(
            f"LLM_MODEL and LLM_FALLBACKS name models without a price ({', '.join(unpriced)}):"
            " the budget would refuse every call to them (app/llm/prices.py)"
        )
    return problems


def _database_problems(settings: Settings) -> list[str]:
    if _is_own_postgres(settings.database_url):
        return []
    return [
        "DATABASE_URL must be the site's own postgresql:// address: not SQLite, nor a role,"
        " password or database of the local server, which are public"
    ]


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


def _issuer_problems(settings: Settings) -> list[str]:
    issuer = settings.oidc_issuer or ""
    if _is_public_https(issuer) and issuer.endswith(ISSUER_PATH):
        return []
    return [
        "OIDC_ISSUER must be the issuer of a self-hosted Logto, on a public https:// name,"
        f" e.g. https://auth.example.com{ISSUER_PATH}"
    ]


def _sign_in_problems(settings: Settings) -> list[str]:
    problems = _issuer_problems(settings)
    if not (settings.oidc_client_id or "").strip():
        problems.append("OIDC_CLIENT_ID must be set, to Waystack's ID at the sign-in service")
    secret = settings.oidc_client_secret
    if secret is None or not secret.get_secret_value().strip():
        problems.append("OIDC_CLIENT_SECRET must be set, to the secret of OIDC_CLIENT_ID")
    if not (settings.logto_management_app_id or "").strip():
        problems.append(
            "LOGTO_MANAGEMENT_APP_ID must be set, to Waystack's machine-to-machine application"
            " in Logto: without it nobody can delete their account there"
        )
    secret = settings.logto_management_app_secret
    if secret is None or not secret.get_secret_value().strip():
        problems.append(
            "LOGTO_MANAGEMENT_APP_SECRET must be set, to the secret of that application"
        )
    return problems


def _is_public_https(address: str) -> bool:
    """Whether this is a plain https address on a public name: no user, port, query or fragment."""
    try:
        parts = urlsplit(address)
    except ValueError:
        return False
    return (
        address == f"https://{parts.netloc}{parts.path}"
        and _PUBLIC_NAME.fullmatch(parts.netloc) is not None
    )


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
