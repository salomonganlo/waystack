"""How AI calls fail: every AI-backed result says whether the AI was used, and when it
was not, why — in words fit for the developer, never raw provider text."""

from dataclasses import dataclass

from langchain_core.exceptions import OutputParserException
from pydantic import ValidationError

from app.domain.enrichment import InvalidEnrichment
from app.domain.evidence import InvalidReview
from app.domain.follow_ups import InvalidFollowUps
from app.domain.goal_interpretation import InvalidInterpretation
from app.llm.factory import NoChatModel

OUTAGE = "AI calls are switched off"
NOT_CONFIGURED = "no AI provider is configured"
TIMED_OUT = "the AI service timed out"
REFUSED_KEY = "the AI service refused its key"
UNUSABLE_ANSWER = "the AI gave an unusable answer"
FAILED = "the AI service failed"
SEARCH_UNAVAILABLE = "search unavailable"


@dataclass(frozen=True, slots=True)
class AIResult[T]:
    """The result of an AI-backed operation, from the AI or from its fixed fallback."""

    value: T
    ai_available: bool
    reason: str | None = None  # set when the fallback was used


class AIOutage(RuntimeError):
    """The outage switch is on: every LLM and Tavily call fails at once."""


def failure_reason(error: Exception) -> str:
    """A short, safe description of why an AI call failed.

    Provider SDKs differ, so this reads only what they share: the exception's class
    name and an HTTP `status_code` attribute. The message is never used: it may quote
    the request or the key.
    """
    match error:
        case AIOutage():
            return OUTAGE
        case NoChatModel():
            return NOT_CONFIGURED
        case TimeoutError():
            return TIMED_OUT
        case (
            OutputParserException()
            | ValidationError()
            | InvalidInterpretation()
            | InvalidFollowUps()
            | InvalidReview()
            | InvalidEnrichment()
        ):
            return UNUSABLE_ANSWER
        case _ if _is_timeout_named(type(error).__name__) or _is_deadline_status(error):
            return TIMED_OUT
        case _ if isinstance(error.__cause__, Exception) and type(error).__name__ == "RetryError":
            return failure_reason(error.__cause__)  # a retry wrapper: what it gave up on
        case _ if getattr(error, "status_code", None) in {401, 403}:
            return REFUSED_KEY
        case _:
            return FAILED


def _is_timeout_named(class_name: str) -> bool:
    """Provider SDKs name their timeouts `...Timeout...`, Google's `DeadlineExceeded`."""
    name = class_name.casefold()
    return "timeout" in name or "deadlineexceeded" in name


def _is_deadline_status(error: Exception) -> bool:
    """Google's SDK reports a timeout as an `APIError` whose status is DEADLINE_EXCEEDED."""
    return getattr(error, "status", None) == "DEADLINE_EXCEEDED" or (
        getattr(error, "code", None) == 504 and type(error).__module__.startswith("google.")
    )
