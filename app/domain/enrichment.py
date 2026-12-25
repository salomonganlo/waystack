"""AI enrichment of a path version: what the chat model and the search may change, and
how their answers are checked before they replace the template text, the fallback doc
links or the plain diff. Pure: no I/O.

Nothing here can change a step's order, membership or levels: each step's text is asked
for in a call of its own, keyed by the id of the step it was asked about, and only text
and links are taken.
"""

from collections.abc import Mapping
from dataclasses import dataclass
from enum import StrEnum
from typing import cast
from urllib.parse import urlsplit

from pydantic import BaseModel, Field

from app.domain.path import AI_HELP_NOTE
from app.domain.resources import Resource
from app.domain.unusable_answer import UnusableAnswer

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


class EnrichmentState(StrEnum):
    """Where the enrichment of a path version stands."""

    DONE = "done"  # every part is written, found or kept as the fallback for good
    OPEN = "open"  # a part is still to do, and an attempt may ask for it
    RUNNING = "running"  # a request holds the claim
    USED_UP = "used up"  # a part is still to do, but the attempts are spent


class StepText(BaseModel):
    """The text the chat model writes for the one step it was asked about."""

    objective: str = Field(description="What the developer will be able to do afterwards.")
    checkpoint: str = Field(description="A small hands-on task that proves the step is done.")
    why_now: str = Field(description="One short sentence: why this step comes at this point.")
    ai_tip: str = Field(
        description="One short tip for using their own AI assistant to learn the step."
    )


class ChangeSummary(BaseModel):
    """What a re-plan changed, and why, in words."""

    summary: str = Field(description="1 to 3 sentences.")


@dataclass(frozen=True, slots=True)
class WrittenText:
    """A step's checked AI text."""

    objective: str
    checkpoint: str
    why_now: str
    ai_tip: str


class InvalidEnrichment(UnusableAnswer):
    """An answer breaks a rule: an empty text, an empty or too long summary, or a search
    without one usable link. The whole answer is a failure, and a final one: asking
    again would give the same."""


class SearchFailed(RuntimeError):
    """The search answered with an error object: it failed this time, not for good."""


def validated_step_text(answer: StepText) -> WrittenText:
    """The step's text, tidied, and cut at a word when too long; raise `InvalidEnrichment`
    when a text is empty."""
    return WrittenText(
        _shortened(answer.objective),
        _checkpoint(answer.checkpoint),
        _shortened(answer.why_now),
        _shortened(answer.ai_tip),
    )


def _checkpoint(text: str) -> str:
    """The checkpoint tidied, and ending with the note that AI help is allowed."""
    note = f" {AI_HELP_NOTE}"
    tidy = _shortened(text, MAX_STEP_TEXT - len(note))
    said = AI_HELP_NOTE.rstrip(".").casefold() in tidy.casefold()  # whatever follows it
    return tidy if said else tidy + note


def validated_summary(answer: ChangeSummary) -> str:
    """The summary, tidied; raise `InvalidEnrichment` when empty or too long."""
    summary = _tidy(answer.summary)
    if len(summary) > MAX_SUMMARY:
        raise InvalidEnrichment(f"a summary must have at most {MAX_SUMMARY} characters")
    return summary


def _tidy(text: str) -> str:
    """`text` with its spaces collapsed; raise `InvalidEnrichment` if empty."""
    tidy = " ".join(text.split())
    if not tidy:
        raise InvalidEnrichment("a text must not be empty")
    return tidy


def _shortened(text: str, limit: int = MAX_STEP_TEXT) -> str:
    """`text` tidied, and when longer than `limit`, cut after its last whole word that
    fits, with an ellipsis (a single overlong word is cut where it must)."""
    tidy = _tidy(text)
    if len(tidy) <= limit:
        return tidy
    room = tidy[: limit - 1]
    if tidy[limit - 1] != " " and " " in room:  # the cut falls inside a word: drop it
        room = room.rsplit(" ", 1)[0]
    return f"{room}…"


def found_resources(response: object) -> tuple[Resource, ...]:
    """The first `MAX_RESOURCES` usable results of a raw Tavily Search response.

    The response is untrusted: only results with a title and an http(s) URL are kept,
    each URL once. Raise `SearchFailed` for the error object the search tool returns on
    a failure, and `InvalidEnrichment` when no usable link is left (the tool answers "no
    results" as text).
    """
    if isinstance(response, Mapping) and "error" in response:
        raise SearchFailed("the search answered with an error")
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
    if "\x00" in title + url:  # Postgres stores no NUL
        return None
    if not title or parts.scheme not in {"http", "https"} or not parts.netloc:
        return None
    return Resource(title, url)
