from starlette.requests import Request

from app.htmx import is_htmx


def _request(headers: dict[str, str]) -> Request:
    raw = [(k.lower().encode(), v.encode()) for k, v in headers.items()]
    return Request({"type": "http", "method": "GET", "headers": raw})


def test_header_present_is_htmx() -> None:
    assert is_htmx(_request({"HX-Request": "true"})) is True


def test_header_absent_is_not_htmx() -> None:
    assert is_htmx(_request({})) is False


def test_empty_header_is_not_htmx() -> None:
    assert is_htmx(_request({"HX-Request": ""})) is False


def test_only_app_htmx_module_reads_the_header() -> None:
    from pathlib import Path

    hits = [
        p.name
        for p in Path("app").rglob("*.py")
        if "HX-Request" in p.read_text() and p.name != "htmx.py"
    ]
    assert hits == []
