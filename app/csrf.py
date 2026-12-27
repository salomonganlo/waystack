"""CSRF protection (D18): a per-session token, checked on every state-changing request.

The token lives in the signed session cookie. Pages carry it: a hidden `csrf_token` field
in plain forms, and an `X-CSRF-Token` header on every htmx request (set once in the base
layout). The token is a secret of the session: it is never logged or stored in the DB.
"""

import secrets
from typing import Annotated

from fastapi import Header, HTTPException, Request, status

from app.htmx import is_htmx

SESSION_TOKEN_KEY = "csrf_token"
HEADER_NAME = "X-CSRF-Token"
FIELD_NAME = "csrf_token"
SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS", "TRACE"})
TOKEN_PREFIX = "/api/"  # where a request may bring a token of its own
FORM_CONTENT_TYPES = ("application/x-www-form-urlencoded", "multipart/form-data")


class InvalidCsrfToken(HTTPException):
    """A state-changing request without the session's token."""


def csrf_token(request: Request) -> str:
    """The session's token, made on first use."""
    token = request.session.get(SESSION_TOKEN_KEY)
    if not isinstance(token, str):
        token = secrets.token_urlsafe(32)
        request.session[SESSION_TOKEN_KEY] = token
    return token


def csrf_context(request: Request) -> dict[str, str]:
    """Template context processor: the token and the names it travels under, in every template."""
    return {
        "csrf_token": csrf_token(request),
        "csrf_header": HEADER_NAME,
        "csrf_field": FIELD_NAME,
    }


def has_form(request: Request) -> bool:
    """Whether the body is a form to Starlette, which reads the media type in any case."""
    content_type = request.headers.get("content-type", "")
    return content_type.strip().lower().startswith(FORM_CONTENT_TYPES)


async def _form_token(request: Request) -> str | None:
    """The token field of a form body, if the request is one. Starlette caches the parsed
    form, so the route still reads its own fields. An uploaded file is not a token."""
    if not has_form(request):
        return None
    value = (await request.form()).get(FIELD_NAME)
    return value if isinstance(value, str) else None


async def verify_csrf(
    request: Request,
    header_token: Annotated[str | None, Header(alias=HEADER_NAME, include_in_schema=False)] = None,
) -> None:
    """App-wide dependency: a state-changing request must send the session's token, in the
    header (htmx, any body) or the form field (plain forms). It declares no body, so a
    route may take JSON. A refused htmx request asks the page to reload, which brings a
    fresh token (the session cookie may be gone, e.g. after a restart without a secret)."""
    if request.method in SAFE_METHODS:
        return
    if request.url.path.startswith(TOKEN_PREFIX) and "authorization" in request.headers:
        return  # judged by that header alone (ADR 0006); no browser adds one by itself
    expected = request.session.get(SESSION_TOKEN_KEY)
    sent = header_token or await _form_token(request)
    if (
        isinstance(expected, str)
        and sent
        and secrets.compare_digest(sent.encode(), expected.encode())
    ):
        return
    headers = {"HX-Refresh": "true"} if is_htmx(request) else None
    raise InvalidCsrfToken(status.HTTP_403_FORBIDDEN, "Missing or invalid CSRF token.", headers)
