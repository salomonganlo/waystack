"""Was this request sent by htmx? The one place the `HX-Request` header is read."""

from fastapi import Request


def is_htmx(request: Request) -> bool:
    """True when the `HX-Request` header is present and non-empty."""
    return bool(request.headers.get("HX-Request"))
