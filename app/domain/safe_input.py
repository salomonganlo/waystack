"""Reading outside text safely: posted numbers of any length, characters that no database or
answer can hold, and web addresses. Pure: no I/O."""

from urllib.parse import SplitResult, urlsplit


def whole_number(raw: str, *, most: int) -> int | None:
    """`raw` as a number from 0 to `most`, when it is plain ASCII digits; else None. Its length
    is checked first: Python refuses to convert thousands of digits."""
    if not (raw.isascii() and raw.isdecimal()):
        return None
    digits = raw.lstrip("0") or "0"
    if len(digits) > len(str(most)):
        return None
    number = int(digits)
    return number if number <= most else None


def is_unicode(text: str) -> bool:
    """Whether UTF-8 can hold `text`: half of a surrogate pair, which JSON and some form
    encodings can spell, is no character."""
    try:
        text.encode()
    except UnicodeEncodeError:
        return False
    return True


def is_storable(text: str) -> bool:
    """Whether the database can hold `text`: Unicode, without the NUL that Postgres refuses."""
    return "\x00" not in text and is_unicode(text)


def web_address(url: str) -> SplitResult | None:
    """The parts of an http(s) address with a host, or None for anything else, malformed
    ones (`http://[`) included."""
    try:
        parts = urlsplit(url)
    except ValueError:
        return None
    return parts if parts.scheme in ("http", "https") and parts.netloc else None
