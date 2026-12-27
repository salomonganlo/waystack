"""CSRF protection (D18): a per-session token, checked on every state-changing request.

The token lives in the signed session cookie, and `GET /api/v1/session` tells it to the website.
That sends it in the `X-CSRF-Token` header, or in the hidden `csrf_token` field of its two plain
forms, which sign out. The token is a secret of the session: it is never logged or stored in the DB.
"""

import secrets
from typing import Annotated

from fastapi import Header, HTTPException, Request, status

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
    header (any body) or the form field (plain forms). It declares no body, so a route may
    take JSON."""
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
    raise InvalidCsrfToken(status.HTTP_403_FORBIDDEN, "Missing or invalid CSRF token.")
