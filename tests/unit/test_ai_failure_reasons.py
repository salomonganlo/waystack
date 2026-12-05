"""Timeouts from every supported provider's client map to the timeout reason."""

from typing import Any

import pytest

from app.llm.failures import TIMED_OUT, failure_reason


# Stand-ins named like the real exceptions, so no provider package is needed.
class DeadlineExceeded(Exception):  # google.api_core.exceptions
    pass


class APITimeoutError(Exception):  # openai, anthropic
    pass


class ReadTimeout(Exception):  # httpx, as raised under ollama
    pass


@pytest.mark.parametrize("error", [DeadlineExceeded, APITimeoutError, ReadTimeout, TimeoutError])
def test_each_providers_timeout_is_reported_as_a_timeout(error: type[Exception]) -> None:
    assert failure_reason(error("details with sk-secret")) == TIMED_OUT


def _real_timeouts() -> list[Any]:
    import anthropic
    import httpx
    import openai
    from google.genai import errors as google_errors
    from tenacity import RetryError

    request = httpx.Request("POST", "https://example.com")
    deadline = google_errors.ServerError(
        504, {"error": {"message": "slow", "status": "DEADLINE_EXCEEDED"}}
    )
    try:
        raise deadline
    except google_errors.ServerError as caught:
        wrapped = RetryError(None)  # pyright: ignore[reportArgumentType]
        wrapped.__cause__ = caught
    return [
        openai.APITimeoutError(request=request),  # pyright: ignore[reportArgumentType]
        anthropic.APITimeoutError(request=request),  # pyright: ignore[reportArgumentType]
        httpx.ReadTimeout("slow", request=request),
        deadline,
        wrapped,
    ]


def test_the_real_provider_timeout_classes_are_reported_as_timeouts() -> None:
    errors = _real_timeouts()

    assert [failure_reason(error) for error in errors] == [TIMED_OUT] * len(errors)
