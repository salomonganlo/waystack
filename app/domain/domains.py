"""Domains: the fixed list a developer picks from, plus free text for the others."""

# Proposed list (D27); a free-text domain that matches one of these, ignoring case, is
# stored as the list entry.
DOMAINS = (
    "fintech",
    "healthtech",
    "e-commerce",
    "edtech",
    "gaming",
    "logistics",
    "media",
    "energy",
    "telecom",
    "public sector",
)


def domain_key(name: str) -> str:
    """The key two spellings of one domain share: whitespace collapsed, case ignored."""
    return " ".join(name.split()).casefold()


MAX_DOMAIN_NAME = 40  # characters in a domain
DOMAIN_ERROR = f"Enter a domain of 1 to {MAX_DOMAIN_NAME} characters."


def checked_domain(raw: str) -> str:
    """The domain as stored: a list entry when `raw` is one ignoring case, else the free
    text with its whitespace collapsed. A blank or too long one raises `ValueError`."""
    name = " ".join(raw.split())
    if not name or len(name) > MAX_DOMAIN_NAME or "\x00" in name:  # Postgres stores no NUL
        raise ValueError(DOMAIN_ERROR)
    return next((listed for listed in DOMAINS if domain_key(listed) == domain_key(name)), name)


def optional_domain(raw: str) -> str | None:
    """`checked_domain`, except that a blank `raw` means no domain."""
    return checked_domain(raw) if raw.strip() else None
