import pytest

from app.domain.safe_input import is_storable, web_address, whole_number


@pytest.mark.parametrize(
    ("raw", "number"),
    [
        ("0", 0),
        ("52", 52),
        ("007", 7),
        ("0" * 5000 + "7", 7),
        ("53", None),
        ("9" * 5000, None),
        ("", None),
        ("-1", None),
        ("+1", None),
        (" 1", None),
        ("1.5", None),
        ("٣", None),
        ("²", None),
    ],
)
def test_a_posted_number(raw: str, number: int | None) -> None:
    assert whole_number(raw, most=52) == number


@pytest.mark.parametrize(
    ("text", "storable"), [("née 🎓", True), ("", True), ("a\x00b", False), ("\ud800", False)]
)
def test_text_the_database_can_hold(text: str, storable: bool) -> None:
    assert is_storable(text) is storable


@pytest.mark.parametrize(
    "url", ["http://[", "https://[not-an-address]/", "javascript:alert(1)", "https://", "x", ""]
)
def test_not_a_web_address(url: str) -> None:
    assert web_address(url) is None


def test_a_web_address() -> None:
    parts = web_address("https://jobs.example.com/acme/1")
    assert parts and (parts.hostname, parts.path) == ("jobs.example.com", "/acme/1")
