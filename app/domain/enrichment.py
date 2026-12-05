"""AI enrichment of a path version: what the chat model and the search may change, and
how their answers are checked before they replace the template text, the official-docs
links or the plain diff. Pure: no I/O.

Nothing here can change a step's order, membership or levels: answers are keyed by the
ids of the steps they were asked about, and only their text and links are taken.
"""

from collections.abc import Collection, Mapping
from dataclasses import dataclass
from enum import StrEnum
from typing import cast
from urllib.parse import urlsplit

from pydantic import BaseModel, Field

from app.domain.resources import Resource

MAX_STEP_TEXT = 400  # characters, for an objective, a checkpoint and a why-now
MAX_SUMMARY = 600  # characters
MAX_RESOURCES = 3
MAX_TITLE = 200  # characters of a resource title; a longer one is cut


class TextSource(StrEnum):
    """Where a step's text, or its resources, came from: not yet enriched, the AI (or
    the search), or the fixed fallback after a failure."""

    PENDING = "pending"
    AI = "ai"
    FALLBACK = "fallback"


class StepText(BaseModel):
    """The text the chat model writes for one step."""

    step_id: int = Field(description="The step's id, exactly as given.")
    objective: str = Field(description="What the developer will be able to do afterwards.")
    checkpoint: str = Field(description="A small hands-on task that proves the step is done.")
    why_now: str = Field(description="One short sentence: why this step comes at this point.")


class StepTexts(BaseModel):
    """The text of every step asked about, one entry per step id."""

    steps: list[StepText] = Field(description="One entry per step id, no other.")


class ChangeSummary(BaseModel):
    """What a re-plan changed, and why, in words."""

    summary: str = Field(description="1 to 3 sentences.")


@dataclass(frozen=True, slots=True)
class WrittenText:
    """A step's checked AI text."""

    objective: str
    checkpoint: str
    why_now: str


class InvalidEnrichment(ValueError):
    """An answer breaks a rule: missing or extra step ids, empty or too long text, an
    empty summary, or a search without one usable link. The whole answer is a failure."""


def validated_step_texts(answer: StepTexts, step_ids: Collection[int]) -> dict[int, WrittenText]:
    """The text of each step in `step_ids`, tidied; raise `InvalidEnrichment` unless the
    answer has exactly one entry per id and every text is fit to show."""
    ids = [text.step_id for text in answer.steps]
    if sorted(ids) != sorted(step_ids):
        raise InvalidEnrichment("the answer must have exactly one entry per step id")
    return {
        text.step_id: WrittenText(
            _tidy(text.objective), _tidy(text.checkpoint), _tidy(text.why_now)
        )
        for text in answer.steps
    }


def validated_summary(answer: ChangeSummary) -> str:
    """The summary, tidied; raise `InvalidEnrichment` when empty or too long."""
    return _tidy(answer.summary, MAX_SUMMARY)


def _tidy(text: str, limit: int = MAX_STEP_TEXT) -> str:
    tidy = " ".join(text.split())
    if not tidy or len(tidy) > limit:
        raise InvalidEnrichment(f"a text must have 1 to {limit} characters")
    return tidy


def found_resources(response: object) -> tuple[Resource, ...]:
    """The first `MAX_RESOURCES` usable results of a raw Tavily Search response.

    The response is untrusted: only results with a title and an http(s) URL are kept,
    each URL once. Raise `InvalidEnrichment` when none is left, or when the response is
    the error object or text the search tool returns on a failure.
    """
    results = (
        cast(Mapping[str, object], response).get("results")
        if isinstance(response, Mapping)
        else None
    )
    if not isinstance(results, list):
        raise InvalidEnrichment("the search answered with no results")
    resources: dict[str, Resource] = {}
    for result in cast(list[object], results):
        if resource := _resource(result):
            resources.setdefault(resource.url, resource)
    if not resources:
        raise InvalidEnrichment("the search found no usable link")
    return tuple(resources.values())[:MAX_RESOURCES]


def _resource(result: object) -> Resource | None:
    if not isinstance(result, Mapping):
        return None
    fields = cast(Mapping[str, object], result)
    title, url = fields.get("title"), fields.get("url")
    if not isinstance(title, str) or not isinstance(url, str):
        return None
    title = " ".join(title.split())[:MAX_TITLE]
    url = url.strip()
    parts = urlsplit(url)
    if not title or parts.scheme not in {"http", "https"} or not parts.netloc:
        return None
    return Resource(title, url)
