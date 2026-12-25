"""When a failed chat call is tried again, and after how long.

The app retries by itself so that each attempt can be metered: the provider SDKs would do it
out of sight. The rules are those of the Anthropic and OpenAI SDKs: a timeout, a lost
connection, HTTP 408, 409, 429 and 5xx; after the delay the provider asks for, or half a
second doubled each time, less up to a quarter at random.
"""

import random
from collections.abc import Mapping
from typing import cast

import httpx
import httpx2
from langchain_core.exceptions import ModelConnectionError, ModelTimeoutError

from app.llm.failures import http_status

FIRST_DELAY, LONGEST_DELAY = 0.5, 8.0  # seconds
LONGEST_ASKED_DELAY = 120.0  # a provider that asks for more is not tried again

_LOST_CONNECTION = (
    ModelConnectionError,
    ModelTimeoutError,
    httpx.TransportError,  # the Google SDK's, not wrapped by LangChain
    httpx2.TransportError,
    TimeoutError,  # the same SDK over aiohttp
    ConnectionError,
)


def retry_delay(error: Exception, retries_made: int) -> float | None:
    """Seconds to wait before trying again after `error`; None when that would not help."""
    headers = _response_headers(error)
    match headers.get("x-should-retry"):
        case "true":
            pass
        case "false":
            return None
        case _ if not _is_transient(error):
            return None
        case _:
            pass
    asked = _asked_delay(headers)
    if asked is not None and asked > 0:
        return asked if asked <= LONGEST_ASKED_DELAY else None
    delay = min(FIRST_DELAY * 2**retries_made, LONGEST_DELAY)
    return delay * (1 - 0.25 * random.random())


def _is_transient(error: Exception) -> bool:
    status = http_status(error)
    if status is not None:
        return status in {408, 409, 429} or status >= 500
    return isinstance(error, _LOST_CONNECTION)


def _response_headers(error: Exception) -> Mapping[str, str]:
    headers = getattr(getattr(error, "response", None), "headers", None)
    return cast(Mapping[str, str], headers) if isinstance(headers, Mapping) else {}


def _asked_delay(headers: Mapping[str, str]) -> float | None:
    for name, per_second in (("retry-after-ms", 1000), ("retry-after", 1)):
        try:
            return float(headers[name]) / per_second
        except (KeyError, ValueError):  # not sent, or a date: no provider here sends one
            continue
    return None
