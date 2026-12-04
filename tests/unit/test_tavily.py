from pydantic import SecretStr

from app.llm.tavily import build_link_reader
from tests.conftest import isolated_settings


def test_without_a_tavily_key_links_are_not_read() -> None:
    assert build_link_reader(isolated_settings(tavily_api_key=None)) is None


def test_with_a_tavily_key_links_are_read_through_tavily_extract() -> None:
    assert callable(build_link_reader(isolated_settings(tavily_api_key=SecretStr("test-key"))))
