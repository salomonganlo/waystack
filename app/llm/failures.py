"""How AI calls fail: every AI-backed result says whether the AI was used, and when it
was not, why — in words fit for the developer, never raw provider text."""

from dataclasses import dataclass
from datetime import datetime

from langchain_core.exceptions import OutputParserException
from pydantic import ValidationError

from app.config import ModelChoice
from app.domain.budget import SpendingLimit
from app.domain.unusable_answer import UnusableAnswer

SWITCHED_OFF = "AI switched off"  # the one phrase for the outage switch, wherever it shows
NOT_CONFIGURED = "no AI provider is configured"
TIMED_OUT = "the AI service timed out"
REFUSED_KEY = "the AI service refused its key"
UNUSABLE_ANSWER = "the AI gave an unusable answer"
FAILED = "the AI service failed"
SEARCH_UNAVAILABLE = "search unavailable"
COMPANY_SEARCH_UNAVAILABLE = "target company search unavailable"


class NoChatModel(LookupError):
    """No chat model is configured: no provider has its key and its package."""


class UnstorableAnswer(UnusableAnswer):
    """A NUL character or half of a surrogate pair in the answer's text: no real text has one,
    and the database stores none."""


class NoStructuredAnswer(OutputParserException):
    """A model gave no structured answer (it skipped the tool call): unlike a malformed
    answer, a later attempt may well succeed. Its reason is the same: an unusable answer."""


class AIOutage(RuntimeError):
    """The outage switch is on: every LLM call fails at once. Tavily searches (the market
    job posts, the step resources) still run; only the linked-page read is skipped."""


class CallRefused(RuntimeError):
    """The app itself did not make a paid call (a limit is reached). `reason` completes the
    AI unavailable notice, so it is written for the developer."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


class BudgetUsedUp(CallRefused):
    """The call would pass `limit`, in the period that started at `since`."""

    def __init__(self, limit: SpendingLimit, now: datetime) -> None:
        super().__init__(limit.used_up(now))
        self.limit = limit
        self.since = limit.period.start(now)


class CutOffAnswer(UnusableAnswer):
    """The answer reached the call's output limit before its end."""


@dataclass(frozen=True, slots=True)
class AIFailure:
    """Why an AI call gave its fallback."""

    reason: str  # developer-facing, as in the notice
    final: bool  # kept for good (a malformed answer) rather than retried later
    refused: bool = False  # the app did not make the call: a limit is reached


@dataclass(frozen=True, slots=True)
class SkippedModel:
    """A model that failed before a later one answered (`model` is None when unnamed)."""

    model: ModelChoice | None
    reason: str


@dataclass(frozen=True, slots=True)
class ModelSwitch:
    """The first model of the order failed and another one answered."""

    first: ModelChoice
    reason: str  # why `first` failed: a safe `failure_reason`, never provider text
    answered_by: ModelChoice


def model_switch_notice(switch: ModelSwitch) -> str:
    """The model switch notice (info, not a warning): what the developer reads."""
    return (
        f"Your chosen model ({switch.first.label}) was unavailable ({switch.reason}),"
        f" so {switch.answered_by.label} answered."
    )


@dataclass(frozen=True, slots=True)
class AIResult[T]:
    """The result of an AI-backed operation: the AI's answer, or the node's fallback
    together with the failure that caused it. `answered_by` names the model that
    answered (None when none did, or the models are unnamed), after the `skipped` ones."""

    value: T
    failure: AIFailure | None = None
    answered_by: ModelChoice | None = None
    skipped: tuple[SkippedModel, ...] = ()

    @property
    def ai_available(self) -> bool:
        return self.failure is None

    @property
    def reason(self) -> str | None:
        return None if self.failure is None else self.failure.reason


def failure_reason(error: Exception) -> str:
    """A short, safe description of why an AI call failed.

    Provider SDKs differ, so this reads only what they share: the exception's class
    name and an HTTP `status_code` attribute. The message is never used: it may quote
    the request or the key.
    """
    match error:
        case AIOutage():
            return SWITCHED_OFF
        case NoChatModel():
            return NOT_CONFIGURED
        case CallRefused():
            return error.reason
        case TimeoutError():
            return TIMED_OUT
        case OutputParserException() | ValidationError() | UnusableAnswer():
            return UNUSABLE_ANSWER
        case _ if _is_timeout_named(type(error).__name__) or _is_deadline_status(error):
            return TIMED_OUT
        case _ if isinstance(error.__cause__, Exception) and type(error).__name__ == "RetryError":
            return failure_reason(error.__cause__)  # a retry wrapper: what it gave up on
        case _ if getattr(error, "status_code", None) in {401, 403}:
            return REFUSED_KEY
        case _:
            return FAILED


def joined_reasons(*reasons: str | None) -> str | None:
    """The reasons as one text for the notice, each said once: one that another already holds,
    such as "3 of 7 steps kept their standard text (the AI service timed out)", is left out.
    None without any."""
    given = tuple(dict.fromkeys(reason for reason in reasons if reason))
    said = (r for r in given if not any(r in other for other in given if other != r))
    return "; ".join(said) or None


def why_search_failed(error: BaseException) -> str:
    """Why a search failed: the app's own reason when it refused the call."""
    return error.reason if isinstance(error, CallRefused) else SEARCH_UNAVAILABLE


def http_status(error: BaseException) -> int | None:
    """The HTTP status a provider SDK's error carries, as `status_code` or (Google) `code`,
    on itself or on the error it wraps; None without one."""
    seen: BaseException | None = error
    while seen is not None:
        for name in ("status_code", "code"):
            if isinstance(status := getattr(seen, name, None), int):
                return status
        seen = seen.__cause__
    return None


def is_final(error: Exception) -> bool:
    """Whether the fallback is kept for good: a malformed answer will not improve, but a
    skipped tool call (no answer at all) is as transient as a timeout."""
    return failure_reason(error) == UNUSABLE_ANSWER and not isinstance(error, NoStructuredAnswer)


def _is_timeout_named(class_name: str) -> bool:
    """Provider SDKs name their timeouts `...Timeout...`, Google's `DeadlineExceeded`."""
    name = class_name.casefold()
    return "timeout" in name or "deadlineexceeded" in name


def _is_deadline_status(error: Exception) -> bool:
    """Google's SDK reports a timeout as an `APIError` whose status is DEADLINE_EXCEEDED."""
    return getattr(error, "status", None) == "DEADLINE_EXCEEDED" or (
        getattr(error, "code", None) == 504 and type(error).__module__.startswith("google.")
    )
