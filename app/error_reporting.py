"""Optional Sentry error reporting (D24): on only when `SENTRY_DSN` is set."""

from typing import Any

import sentry_sdk
from sentry_sdk.types import DataCollectionUserOptions

from app.config import Settings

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
}

FILTERED = "[Filtered]"


def scrub_event(event: Any, hint: Any) -> Any:
    """The one `before_send`: what leaves the machine is the error's type, its stack frames
    (file, function, line) and the request's method and path. Everything that could hold what
    a developer typed (goal, evidence, emails, keys) is dropped or replaced, whatever put it
    there: the request, the exception message, a log message, local variables, breadcrumb data."""
    request = event.get("request")
    if request is not None:
        event["request"] = {key: request[key] for key in ("method", "url") if key in request}
    for field in ("user", "extra", "contexts", "logentry"):
        event.pop(field, None)
    if "message" in event:
        event["message"] = FILTERED
    for exception in event.get("exception", {}).get("values", []):
        exception["value"] = FILTERED
        for frame in exception.get("stacktrace", {}).get("frames", []):
            for field in ("vars", "pre_context", "context_line", "post_context"):
                frame.pop(field, None)
    for crumb in event.get("breadcrumbs", {}).get("values", []):
        crumb.pop("data", None)
    return event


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
        before_send=scrub_event,
        max_request_body_size="never",
    )
