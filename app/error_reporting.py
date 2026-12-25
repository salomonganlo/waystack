"""Optional Sentry error reporting (D24): on only when `SENTRY_DSN` is set."""

from contextvars import Context
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Any, cast

import sentry_sdk
from sentry_sdk.integrations.fastapi import FastApiIntegration
from sentry_sdk.integrations.starlette import StarletteIntegration
from sentry_sdk.types import DataCollectionUserOptions

from app.config import Settings
from app.domain.budget import WARN_AT, Period, SiteWarning, in_dollars

# sentry-sdk 3 replaced `send_default_pii` by `data_collection`: collect no user identity,
# cookies, headers, bodies, query strings, local variables or database query data.
_DATA_COLLECTION: DataCollectionUserOptions = {
    "user_info": False,
    "cookies": {"mode": "off"},
    "http_headers": {"request": {"mode": "off"}},
    "http_bodies": [],
    "url_query_params": {"mode": "off"},
    "stack_frame_variables": False,
    "database_query_data": False,
    "gen_ai": {"inputs": False, "outputs": False},
}

# An allow-list: `auto_enabling_integrations=False` leaves out the AI-provider, LangChain,
# LangGraph, HTTP-client and SQLAlchemy integrations, which would report prompts, answers,
# URLs and queries (and would report an error the app then handles, as the AI fallback).
_INTEGRATIONS = [FastApiIntegration(), StarletteIntegration()]

# What a span keeps of its attributes (it is sent only with a non-zero trace sample rate).
_SPAN_ATTRIBUTES = frozenset(
    {"sentry.op", "http.request.method", "http.response.status_code", "http.route"}
)

FILTERED = "[Filtered]"
SERVER_NAME = "waystack"  # the machine's hostname can name a person


# The only messages that leave the machine: compared whole, so nothing typed can be in one.
_OWN_MESSAGES = frozenset(
    SiteWarning(period, date.min, Decimal(0), percent).text
    for period in Period
    for percent in WARN_AT
)


def scrub_event(event: Any, hint: Any) -> Any:
    """The one `before_send`: what leaves the machine is the error's type, its stack frames
    (relative file name, function, line) and the request's method and path. Everything that
    could hold what a developer typed (goal, evidence, emails, keys) is dropped or replaced,
    whatever put it there: the request, the exception message, a log message, local variables,
    breadcrumb data. The only messages kept are the app's own fixed warnings.
    Absolute paths and the hostname go too."""
    request = event.get("request")
    if request is not None:
        event["request"] = {key: request[key] for key in ("method", "url") if key in request}
    for field in ("user", "extra", "contexts", "logentry"):
        event.pop(field, None)
    if "message" in event and event["message"] not in _OWN_MESSAGES:
        event["message"] = FILTERED
    for exception in event.get("exception", {}).get("values", []):
        exception["value"] = FILTERED
    for crumb in event.get("breadcrumbs", {}).get("values", []):
        crumb.pop("data", None)
    _scrub_frames(event)
    return event


def _scrub_frames(part: Any) -> None:
    """Every stack in the event, wherever the SDK puts one: an event without an exception has the
    thread's. A frame keeps its function, line and relative file name."""
    if isinstance(part, list):
        for item in cast(list[Any], part):
            _scrub_frames(item)
    elif isinstance(part, dict):
        fields = cast(dict[str, Any], part)
        for frame in fields.get("frames") or ():
            for field in ("abs_path", "vars", "pre_context", "context_line", "post_context"):
                frame.pop(field, None)
            if name := frame.get("filename"):  # the SDK falls back to the absolute one
                frame["filename"] = Path(name).name if Path(name).is_absolute() else name
        for value in fields.values():
            _scrub_frames(value)


def scrub_span(span: Any, hint: Any) -> Any:
    """The `before_send_span`: a span keeps its name, ids, timing, status and a few
    attributes; its other attributes (prompts, queries, URLs, paths) are dropped."""
    span["attributes"] = {
        key: value for key, value in span.get("attributes", {}).items() if key in _SPAN_ATTRIBUTES
    }
    return span


def init_error_reporting(settings: Settings) -> None:
    """Start Sentry once, at app startup; without a DSN nothing starts and nothing is sent."""
    if settings.sentry_dsn is None:
        return
    sentry_sdk.init(
        dsn=settings.sentry_dsn.get_secret_value(),
        environment=settings.sentry_environment,
        release=settings.sentry_release,
        traces_sample_rate=settings.sentry_traces_sample_rate,
        data_collection=_DATA_COLLECTION,
        server_name=SERVER_NAME,
        before_send=scrub_event,
        before_send_span=scrub_span,
        auto_enabling_integrations=False,
        integrations=_INTEGRATIONS,
        max_request_body_size="never",
    )


def report_site_warning(warning: SiteWarning) -> None:
    """Send the warning as an event of its own, if error reporting is on. In an empty context:
    the event knows nothing of the request that happened to pass the threshold. The period and
    the amount are in the fingerprint, so each warning opens a new issue."""
    fingerprint = [
        "site-budget",
        warning.period,
        warning.since.isoformat(),
        in_dollars(warning.most),
        str(warning.percent),
    ]
    Context().run(
        sentry_sdk.capture_event,
        {"message": warning.text, "level": "warning", "fingerprint": fingerprint},
    )
