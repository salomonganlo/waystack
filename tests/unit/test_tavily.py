from pydantic import SecretStr

from app.llm.tavily import build_link_reader, build_market_search, build_resource_search
from tests.conftest import isolated_settings


def test_without_a_tavily_key_links_are_not_read() -> None:
    assert build_link_reader(isolated_settings(tavily_api_key=None)) is None


def test_with_a_tavily_key_links_are_read_through_tavily_extract() -> None:
    assert callable(build_link_reader(isolated_settings(tavily_api_key=SecretStr("test-key"))))


def test_without_a_tavily_key_no_resources_are_searched() -> None:
    assert build_resource_search(isolated_settings(tavily_api_key=None)) is None


def test_with_a_tavily_key_resources_are_searched_through_tavily_search() -> None:
    settings = isolated_settings(tavily_api_key=SecretStr("test-key"))
    assert callable(build_resource_search(settings))


def test_without_a_tavily_key_no_job_posts_are_searched() -> None:
    assert build_market_search(isolated_settings(tavily_api_key=None)) is None


def test_with_a_tavily_key_job_posts_are_searched_through_tavily_search() -> None:
    settings = isolated_settings(tavily_api_key=SecretStr("test-key"))
    assert callable(build_market_search(settings))
