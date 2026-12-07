from pathlib import Path

import pytest
from starlette.requests import Request

from app.htmx import is_htmx

APP_DIR = Path(__file__).resolve().parents[2] / "app"


def _request(headers: dict[str, str]) -> Request:
    raw = [(k.lower().encode(), v.encode()) for k, v in headers.items()]
    return Request({"type": "http", "method": "GET", "headers": raw})


@pytest.mark.parametrize(
    ("headers", "expected"),
    [
        ({"HX-Request": "true"}, True),
        ({}, False),
        ({"HX-Request": ""}, False),
    ],
    ids=["present", "absent", "empty"],
)
def test_is_htmx_follows_the_header(headers: dict[str, str], expected: bool) -> None:
    assert is_htmx(_request(headers)) is expected


def test_only_app_htmx_module_reads_the_header() -> None:
    sources = list(APP_DIR.rglob("*.py"))
    assert sources
    hits = [p.name for p in sources if "HX-Request" in p.read_text() and p.name != "htmx.py"]
    assert hits == []
