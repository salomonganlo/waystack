"""CSRF protection (D18): a per-session token, checked on every state-changing request.

The token lives in the signed session cookie. Pages carry it: a hidden `csrf_token` field
in plain forms, and an `X-CSRF-Token` header on every htmx request (set once in the base
layout). The token is a secret of the session: it is never logged or stored in the DB.
"""

import secrets
from typing import Annotated

from fastapi import Form, Header, HTTPException, Request, status

SESSION_TOKEN_KEY = "csrf_token"
HEADER_NAME = "X-CSRF-Token"
FIELD_NAME = "csrf_token"
SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS", "TRACE"})


def csrf_token(request: Request) -> str:
    """The session's token, made on first use."""
    token = request.session.get(SESSION_TOKEN_KEY)
    if not isinstance(token, str):
        token = secrets.token_urlsafe(32)
        request.session[SESSION_TOKEN_KEY] = token
    return token


def csrf_context(request: Request) -> dict[str, str]:
    """Template context processor: `csrf_token` is available in every template."""
    return {"csrf_token": csrf_token(request)}


def verify_csrf(
    request: Request,
    header_token: Annotated[str | None, Header(alias=HEADER_NAME)] = None,
    form_token: Annotated[str | None, Form(alias=FIELD_NAME)] = None,
) -> None:
    """App-wide dependency: a state-changing request must send the session's token, in the
    header (htmx) or the form field (plain forms). A plain `def`, so FastAPI runs it in the
    threadpool and it never holds the event loop (D15)."""
    if request.method in SAFE_METHODS:
        return
    expected = request.session.get(SESSION_TOKEN_KEY)
    sent = header_token or form_token
    if (
        not isinstance(expected, str)
        or not sent
        or not secrets.compare_digest(sent.encode(), expected.encode())
    ):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Missing or invalid CSRF token.")
