"""Target companies: up to five companies a developer would like to work for, named on a
roadmap (#111). Their current posts are searched on their own hiring pages and shown apart
from the market's posts; they never set the order. Pure: no I/O.
"""

from collections.abc import Iterable, Sequence
from dataclasses import replace

from app.domain.domains import domain_key
from app.domain.market import ATS_HOSTS, CompanyPosts, Post, PostSearch, search_query

MAX_TARGET_COMPANIES = 5
MAX_COMPANY_NAME = 60  # characters
MIN_PREFIX_MATCH = 4  # characters: a shorter key only counts when it is the whole key
TOO_MANY_COMPANIES = f"Up to {MAX_TARGET_COMPANIES} target companies per roadmap."
COMPANY_NAME_ERROR = f"Enter a company name of 1 to {MAX_COMPANY_NAME} characters."


def company_key(name: str) -> str:
    """The key two spellings of one company share, and the one an ATS URL gives: letters
    and digits only, case ignored ("CareLink", "care-link" and "carelink" are one)."""
    return "".join(char for char in name.casefold() if char.isalnum())


def checked_company_name(raw: str) -> str:
    """The name as stored: whitespace collapsed. One that is blank, too long, or has no
    letter or digit raises `ValueError`."""
    name = " ".join(raw.split())
    if not company_key(name) or len(name) > MAX_COMPANY_NAME:
        raise ValueError(COMPANY_NAME_ERROR)
    return name


def company_search(company: str, role: str) -> PostSearch:
    """The search of one company's own hiring pages (the ATS hosts): only its name, the
    role and "remote", nothing else about the developer (D28)."""
    return PostSearch(search_query(f"{company} {role}", None), ATS_HOSTS)


def match_length(board_key: str, key: str) -> int:
    """How much of a company's `key` the ATS URL's `board_key` matches, 0 for none: the
    same key, or one a prefix of the other of at least `MIN_PREFIX_MATCH` characters
    ("carelink" matches "carelinkhealth")."""
    if board_key == key:
        return len(key)
    shorter, longer = sorted((board_key, key), key=len)
    return len(shorter) if len(shorter) >= MIN_PREFIX_MATCH and longer.startswith(shorter) else 0


def own_posts(posts: Iterable[Post], company: str) -> list[Post]:
    """The `posts` on `company`'s own hiring pages: the ATS URL names it."""
    key = company_key(company)
    return [post for post in posts if match_length(company_key(post.company), key)]


def claimed(groups: Sequence[CompanyPosts], keys: Sequence[str]) -> tuple[CompanyPosts, ...]:
    """`groups` (one per company, its match key in `keys`) with each post kept only by the
    company it matches best, so no two companies claim it: the longest match, then the key
    closest to the board's, then the first named. A failed company keeps its claim: the
    post is then shown by no one."""

    def owner(post: Post) -> int:
        board = company_key(post.company)
        return max(
            range(len(keys)),
            key=lambda index: (
                match_length(board, keys[index]),
                -abs(len(keys[index]) - len(board)),
                -index,
            ),
        )

    return tuple(
        replace(group, posts=tuple(post for post in group.posts if owner(post) == index))
        for index, group in enumerate(groups)
    )


def shared_domain(domains: Iterable[str | None], target_domain: str | None) -> str | None:
    """The domain at least two target companies share (the most shared; a tie: the first
    named), to suggest as the target domain; None when it already is the target domain.
    Only a suggestion: it never sets the target domain."""
    named: dict[str, list[str]] = {}
    for domain in domains:
        if domain:
            named.setdefault(domain_key(domain), []).append(domain)
    if not named:
        return None
    most = max(named.values(), key=len)
    if len(most) < 2 or domain_key(most[0]) == domain_key(target_domain or ""):
        return None
    return most[0]
