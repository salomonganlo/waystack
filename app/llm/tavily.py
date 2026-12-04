"""Tavily Extract: reads a public link for the evidence review, so our server never
fetches a developer's URL itself."""

from collections.abc import Awaitable, Callable

from langchain_tavily import TavilyExtract

from app.config import Settings

type ReadLink = Callable[[str], Awaitable[object]]
"""Reads one public link through Tavily Extract: the raw Extract response."""


def build_link_reader(settings: Settings) -> ReadLink | None:
    """A reader of one link through Tavily Extract; None when no Tavily key is set."""
    if settings.tavily_api_key is None:
        return None
    tool = TavilyExtract(tavily_api_key=settings.tavily_api_key, extract_depth="basic")

    async def read_link(url: str) -> object:
        # The raw response, an `{"error": ...}` object, or a handled tool error as text:
        # `page_text` sorts them out.
        return await tool.ainvoke({"urls": [url]})

    return read_link
