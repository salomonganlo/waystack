"""Tavily: Extract reads a public link for the evidence review, so our server never
fetches a developer's URL itself; Search finds current resources for a path's steps.

Each builder hands langchain-tavily the key as plain text: its wrapper stringifies a
`SecretStr` before validating it, so it would keep the mask "**********" (#181)."""

from collections.abc import Awaitable, Callable

from langchain_tavily import TavilyExtract, TavilySearch
from langchain_tavily._utilities import TavilySearchAPIWrapper

from app.config import Settings
from app.domain.market import PostSearch

type ReadLink = Callable[[str], Awaitable[object]]
"""Reads one public link through Tavily Extract: the raw Extract response."""


def build_link_reader(settings: Settings) -> ReadLink | None:
    """A reader of one link through Tavily Extract; None when no Tavily key is set."""
    if settings.tavily_api_key is None:
        return None
    tool = TavilyExtract(
        tavily_api_key=settings.tavily_api_key.get_secret_value(), extract_depth="basic"
    )

    async def read_link(url: str) -> object:
        # The raw response, an `{"error": ...}` object, or a handled tool error as text:
        # `page_text` sorts them out.
        return await tool.ainvoke({"urls": [url]})

    return read_link


type SearchResources = Callable[[str], Awaitable[object]]
"""Runs one Tavily Search query: the raw Search response."""

SEARCH_RESULTS = 5  # asked for, so that a few are left once unusable links are dropped


def build_resource_search(settings: Settings) -> SearchResources | None:
    """A Tavily Search for learning resources; None when no Tavily key is set."""
    if settings.tavily_api_key is None:
        return None
    tool = TavilySearch(
        tavily_api_key=settings.tavily_api_key.get_secret_value(),
        max_results=SEARCH_RESULTS,
        topic="general",
        search_depth="basic",
    )

    async def search(query: str) -> object:
        # The raw response, an `{"error": ...}` object, or a handled tool error as text:
        # `found_resources` sorts them out.
        return await tool.ainvoke({"query": query})

    return search


type SearchPosts = Callable[[PostSearch], Awaitable[object]]
"""Runs one Tavily Search of job posts: the raw Search response."""


def build_market_search(settings: Settings) -> SearchPosts | None:
    """A Tavily Search of job posts on the allowlist; None when no Tavily key is set.

    It calls the API wrapper itself: the tool's input schema has no
    `filter_by_published_date`, which keeps only results dated within the month.
    """
    if settings.tavily_api_key is None:
        return None
    key = settings.tavily_api_key.get_secret_value()  # typed SecretStr: see the module docs
    wrapper = TavilySearchAPIWrapper(tavily_api_key=key)  # pyright: ignore[reportArgumentType]

    async def search(request: PostSearch) -> object:
        # The raw response; a failure raises, and `check_market` falls back.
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
            include_usage=None,
            exact_match=None,
            filter_by_published_date=request.filter_by_published_date,
            include_published_date=True,
        )

    return search
