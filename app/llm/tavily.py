"""Tavily: Extract reads a public link for the evidence review, so our server never
fetches a developer's URL itself; Search finds current resources for a path's steps.

Each builder hands langchain-tavily the key as plain text (see `_plain_key`): the API
wrapper's before-validator reads it with `langchain_core.utils.get_from_dict_or_env`,
which calls `str()` on it, and `str()` of a `SecretStr` is its mask (#181).

Every call passes `metered` (`paid_calls`), so a meter can refuse it: the builder's function
then raises `CallRefused`. Tavily is asked for the credits each call used."""

import re
from collections.abc import Awaitable, Callable, Mapping
from decimal import Decimal
from typing import cast

from langchain_tavily import TavilyExtract, TavilySearch
from langchain_tavily._utilities import TavilySearchAPIWrapper

from app.config import TAVILY_API, Settings
from app.domain.market import PostSearch
from app.llm.paid_calls import (
    CallMeter,
    Outcome,
    PaidCall,
    failed_outcome,
    metered,
)
from app.llm.prices import EXTRACT_CREDITS, FREE, SEARCH_CREDITS, credits_cost


def _plain_key(settings: Settings) -> str | None:
    """The Tavily key as plain text; None when no key is set. Any other address than Tavily's
    own gets a stand-in, as the client sends some key with each call.

    langchain-tavily turns whatever key it is given into a string before wrapping it in
    its own `SecretStr`, so a `SecretStr` from us would reach Tavily as "**********" and
    every call would be refused (#181).
    """
    if settings.tavily_api_key is None:
        return None
    if settings.tavily_api_url != TAVILY_API:
        return "not-the-key"
    return settings.tavily_api_key.get_secret_value()


async def _paid(
    meter: CallMeter,
    kind: str,
    operation: str,
    credits: int | None,
    call: Callable[[], Awaitable[object]],
) -> object:
    """The raw response of one Tavily call, metered: `credits` is the most it uses, None
    when that is not known."""
    most = None if credits is None else credits_cost(credits)
    paid = PaidCall(kind, "tavily", operation, most)
    async with metered(meter, paid) as attempt:
        try:
            response: object = await call()
        except Exception as error:
            attempt.outcome = failed_outcome(_status(error))
            raise
        # The LangChain tools answer with a failure rather than raise it.
        if isinstance(response, Mapping):
            response = fields = cast(Mapping[str, object], response)
            if "error" in fields:
                attempt.outcome = failed_outcome(_status(fields["error"]))
            else:
                attempt.cost = _credits_used(fields)
        elif operation == EXTRACT:  # its text for "no page": a page that fails is free
            attempt.outcome, attempt.cost = Outcome.ANSWERED, FREE
    return response


EXTRACT = "extract"


def _status(error: object) -> int | None:
    """The HTTP status in langchain-tavily's plain `Exception("Error 401: Unauthorized")`."""
    found = re.match(r"Error (\d{3}):", str(error))
    return int(found[1]) if found else None


def _credits_used(response: Mapping[str, object]) -> Decimal | None:
    """What the response's `usage` comes to; None without one."""
    match response.get("usage"):
        case {"credits": int() | float() as used} if used >= 0:
            return credits_cost(Decimal(str(used)))
        case _:
            return None


type ReadLink = Callable[[str], Awaitable[object]]
"""Reads one public link through Tavily Extract: the raw Extract response."""


def build_link_reader(settings: Settings, meter: CallMeter) -> ReadLink | None:
    """A reader of one link through Tavily Extract; None when no Tavily key is set."""
    if (key := _plain_key(settings)) is None:
        return None
    tool = TavilyExtract(
        tavily_api_key=key,
        api_base_url=settings.tavily_api_url,
        extract_depth="basic",
        include_usage=True,
    )

    async def read_link(url: str) -> object:
        # The raw response, an `{"error": ...}` object, or a handled tool error as text:
        # `page_text` sorts them out.
        return await _paid(
            meter, "read_link", EXTRACT, EXTRACT_CREDITS, lambda: tool.ainvoke({"urls": [url]})
        )

    return read_link


type SearchResources = Callable[[str], Awaitable[object]]
"""Runs one Tavily Search query: the raw Search response."""

SEARCH_RESULTS = 5  # asked for, so that a few are left once unusable links are dropped


def build_resource_search(settings: Settings, meter: CallMeter) -> SearchResources | None:
    """A Tavily Search for learning resources; None when no Tavily key is set."""
    if (key := _plain_key(settings)) is None:
        return None
    tool = TavilySearch(
        tavily_api_key=key,
        api_base_url=settings.tavily_api_url,
        max_results=SEARCH_RESULTS,
        topic="general",
        search_depth="basic",
        include_usage=True,
    )

    async def search(query: str) -> object:
        # The raw response, an `{"error": ...}` object, or a handled tool error as text:
        # `found_resources` sorts them out.
        return await _paid(
            meter,
            "find_resources",
            "search",
            SEARCH_CREDITS["basic"],
            lambda: tool.ainvoke({"query": query}),
        )

    return search


type SearchPosts = Callable[[PostSearch], Awaitable[object]]
"""Runs one Tavily Search of job posts: the raw Search response."""


def build_market_search(settings: Settings, meter: CallMeter) -> SearchPosts | None:
    """A Tavily Search of job posts on the allowlist; None when no Tavily key is set.

    It calls the API wrapper itself: the tool's input schema has no
    `filter_by_published_date`, which keeps only results dated within the month.
    """
    if (key := _plain_key(settings)) is None:
        return None
    wrapper = TavilySearchAPIWrapper.model_validate(
        {"tavily_api_key": key, "api_base_url": settings.tavily_api_url}
    )

    async def search(request: PostSearch) -> object:
        # The raw response; a failure raises, and `check_market` falls back.
        credits = SEARCH_CREDITS.get(request.search_depth)
        return await _paid(meter, "search_posts", "search", credits, lambda: send(request))

    async def send(request: PostSearch) -> object:
        return await wrapper.raw_results_async(
            query=request.query,
            max_results=request.max_results,
            search_depth=request.search_depth,  # pyright: ignore[reportArgumentType]
            include_domains=list(request.include_domains),
            exclude_domains=None,
            include_answer=None,
            include_raw_content=request.include_raw_content,  # pyright: ignore[reportArgumentType]
            include_images=None,
            include_image_descriptions=None,
            include_favicon=None,
            topic="general",
            time_range=request.time_range,  # pyright: ignore[reportArgumentType]
            country=None,
            auto_parameters=None,
            start_date=None,
            end_date=None,
            include_usage=True,
            exact_match=None,
            filter_by_published_date=request.filter_by_published_date,
            include_published_date=True,
        )

    return search
