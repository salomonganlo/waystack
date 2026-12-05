"""Timeouts from every supported provider's client map to the timeout reason."""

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
