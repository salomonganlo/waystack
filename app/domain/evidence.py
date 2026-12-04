"""Evidence for a step's checkpoint, and its review: what the developer may submit, and
how the LLM's verdict is checked before it counts. Pure: no I/O."""

from dataclasses import dataclass
from enum import StrEnum
from typing import Annotated, Literal

from pydantic import (
    AfterValidator,
    BaseModel,
    BeforeValidator,
    Field,
    HttpUrl,
    StringConstraints,
    TypeAdapter,
)

MIN_TEXT, MAX_TEXT = 20, 10_000
MAX_HINT = 300  # characters

TEXT_ERROR = f"Write {MIN_TEXT} to {MAX_TEXT:,} characters about your checkpoint."
LINK_ERROR = "The link must start with http:// or https:// and name a public page."


_HTTP_URL = TypeAdapter(HttpUrl)


def _http_url(link: str | None) -> str | None:
    """`link` as given, once it parses as an http(s) URL with a host."""
    if link is not None:
        _HTTP_URL.validate_python(link)
    return link


class Evidence(BaseModel):
    """A written answer or pasted code, and an optional public http(s) link."""

    text: Annotated[
        str, StringConstraints(strip_whitespace=True, min_length=MIN_TEXT, max_length=MAX_TEXT)
    ]
    link: Annotated[
        str | None, BeforeValidator(lambda raw: raw.strip() or None), AfterValidator(_http_url)
    ] = None


EVIDENCE_ERRORS = {"text": TEXT_ERROR, "link": LINK_ERROR}


class Verdict(StrEnum):
    DONE = "done"
    NOT_YET = "not_yet"


class ReviewAnswer(BaseModel):
    """The LLM's review of evidence against a step's checkpoint."""

    verdict: Literal["done", "not_yet"] = Field(
        description="done when the evidence shows the checkpoint at the target level."
    )
    hint: str | None = Field(
        default=None,
        description=f"For not_yet only: one concrete next action, at most {MAX_HINT} characters.",
    )


@dataclass(frozen=True, slots=True)
class Review:
    """A checked review: a verdict, and exactly one hint when not yet."""

    verdict: Verdict
    hint: str | None = None


class InvalidReview(ValueError):
    """The LLM's review breaks the rules: a not-yet without a usable hint."""


def validated_review(answer: ReviewAnswer) -> Review:
    """The review in `answer`; a done verdict drops any hint, a not-yet needs one."""
    verdict = Verdict(answer.verdict)
    if verdict is Verdict.DONE:
        return Review(verdict)
    hint = " ".join((answer.hint or "").split())
    if not hint or len(hint) > MAX_HINT:
        raise InvalidReview("a not-yet review needs one hint of at most 300 characters")
    return Review(verdict, hint)
