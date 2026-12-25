"""Temporary-email domains: throwaway mailboxes that can't stand for a developer's account."""

from functools import cache
from pathlib import Path

from email_validator import validate_email

BLOCKLIST_PATH = Path(__file__).parents[1] / "data" / "disposable_email_blocklist.conf"


@cache
def _temporary_domains() -> frozenset[str]:
    """The listed domains, lower case and in ASCII (IDNA) form; the file is read once."""
    return frozenset(BLOCKLIST_PATH.read_text(encoding="ascii").split())


def with_parents(domain: str) -> list[str]:
    """`a.b.com` gives `a.b.com`, `b.com` and `com`."""
    labels = domain.split(".")
    return [".".join(labels[start:]) for start in range(len(labels))]


def is_temporary_email(address: str) -> bool:
    """Whether the address's domain, or a parent of it, is a known temporary-email domain.

    Spaces around the address and one trailing dot are ignored. A malformed address raises
    `ValueError`: it is not on the list, but it must never pass as a good one.
    """
    checked = validate_email(
        address.strip().removesuffix("."), allow_quoted_local=True, check_deliverability=False
    )
    return not _temporary_domains().isdisjoint(with_parents(checked.ascii_domain))
