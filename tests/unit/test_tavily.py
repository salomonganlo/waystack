import asyncio
from collections.abc import Awaitable, Callable
from contextlib import suppress
from typing import Any

import pytest
from langchain_tavily._utilities import TavilyExtractAPIWrapper, TavilySearchAPIWrapper
from pydantic import SecretStr

from app.config import Settings
from app.domain.market import PostSearch
from app.llm.paid_calls import CallMeter, LogMeter
from app.llm.tavily import build_link_reader, build_market_search, build_resource_search
from tests.conftest import isolated_settings


def test_without_a_tavily_key_links_are_not_read() -> None:
    assert build_link_reader(isolated_settings(tavily_api_key=None), meter=LogMeter()) is None


def test_with_a_tavily_key_links_are_read_through_tavily_extract() -> None:
    assert callable(
        build_link_reader(isolated_settings(tavily_api_key=SecretStr("test-key")), meter=LogMeter())
    )


def test_without_a_tavily_key_no_resources_are_searched() -> None:
    assert build_resource_search(isolated_settings(tavily_api_key=None), meter=LogMeter()) is None


def test_with_a_tavily_key_resources_are_searched_through_tavily_search() -> None:
    settings = isolated_settings(tavily_api_key=SecretStr("test-key"))
    assert callable(build_resource_search(settings, meter=LogMeter()))


def test_without_a_tavily_key_no_job_posts_are_searched() -> None:
    assert build_market_search(isolated_settings(tavily_api_key=None), meter=LogMeter()) is None


def test_with_a_tavily_key_job_posts_are_searched_through_tavily_search() -> None:
    settings = isolated_settings(tavily_api_key=SecretStr("test-key"))
    assert callable(build_market_search(settings, meter=LogMeter()))


@pytest.mark.parametrize(
    ("build", "argument", "wrapper_class"),
    [
        (build_link_reader, "https://example.com/post", TavilyExtractAPIWrapper),
        (build_resource_search, "learn FastAPI", TavilySearchAPIWrapper),
        (build_market_search, PostSearch("Python backend", ("lever.co",)), TavilySearchAPIWrapper),
    ],
    ids=["link-reader", "resource-search", "market-search"],
)
def test_tavily_is_handed_the_real_key_not_its_mask(
    monkeypatch: pytest.MonkeyPatch,
    build: Callable[[Settings, CallMeter], Callable[..., Awaitable[object]] | None],
    argument: object,
    wrapper_class: type[TavilySearchAPIWrapper | TavilyExtractAPIWrapper],
) -> None:
    keys_sent: list[str] = []

    async def raw_results_async(
        self: TavilySearchAPIWrapper | TavilyExtractAPIWrapper, **_: object
    ) -> dict[str, object]:
        keys_sent.append(self.tavily_api_key.get_secret_value())
        return {"results": []}

    monkeypatch.setattr(wrapper_class, "raw_results_async", raw_results_async)
    call_tavily = build(isolated_settings(tavily_api_key=SecretStr("test-key")), LogMeter())
    assert call_tavily is not None

    async def call() -> object:
        return await call_tavily(argument)

    asyncio.run(call())

    assert keys_sent == ["test-key"]


@pytest.mark.parametrize(
    ("build", "argument", "route"),
    [
        (build_link_reader, "https://example.com/post", "/extract"),
        (build_resource_search, "learn FastAPI", "/search"),
        (build_market_search, PostSearch("Python backend", ("lever.co",)), "/search"),
    ],
    ids=["link-reader", "resource-search", "market-search"],
)
def test_another_address_is_called_as_given_and_never_gets_the_key(
    build: Callable[[Settings, CallMeter], Callable[..., Awaitable[object]] | None],
    argument: object,
    route: str,
) -> None:
    """The browser tests give an address of this machine, so that nothing leaves it. As with
    GitHub's token, only Tavily itself gets the key."""
    called: list[str] = []
    sent: list[bytes] = []

    async def answer(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        request = await reader.readuntil(b"\r\n\r\n")
        called.append(request.decode().split()[1])
        sent.append(request)
        writer.write(b"HTTP/1.1 503 Unavailable\r\nContent-Length: 0\r\nConnection: close\r\n\r\n")
        await writer.drain()
        writer.close()

    async def call() -> None:
        async with await asyncio.start_server(answer, "127.0.0.1", 0) as server:
            host, port = server.sockets[0].getsockname()
            settings = isolated_settings(
                tavily_api_key=SecretStr("test-key"), tavily_api_url=f"http://{host}:{port}/"
            )
            call_tavily = build(settings, LogMeter())
            assert call_tavily is not None
            with suppress(Exception):  # the market search raises, the tools answer the failure
                await call_tavily(argument)

    asyncio.run(call())

    assert called == [route]  # the address ends with a slash, and the path has only one
    assert b"test-key" not in sent[0]


def test_a_market_search_sends_the_allowlist_the_month_and_the_published_date_filter(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sent: dict[str, Any] = {}

    async def raw_results_async(self: object, **kwargs: Any) -> dict[str, object]:
        sent.update(kwargs)
        return {"results": []}

    monkeypatch.setattr(TavilySearchAPIWrapper, "raw_results_async", raw_results_async)
    search = build_market_search(
        isolated_settings(tavily_api_key=SecretStr("test-key")), meter=LogMeter()
    )
    assert search is not None

    async def ask() -> object:
        return await search(PostSearch("Python backend remote", ("lever.co", "greenhouse.io")))

    response = asyncio.run(ask())

    assert response == {"results": []}
    assert sent["query"] == "Python backend remote"
    assert sent["include_domains"] == ["lever.co", "greenhouse.io"]
    assert (sent["time_range"], sent["max_results"], sent["search_depth"]) == ("month", 20, "basic")
    assert sent["filter_by_published_date"] is True
    assert sent["include_published_date"] is True  # the date filter does not return the date
    assert sent["include_raw_content"] == "text"  # the page text the LLM reads (#109)
