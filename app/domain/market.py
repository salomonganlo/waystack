"""Planning core, market demand: which search results are real job posts, how often each
skill appears in them, and how that orders a role goal's target skills. Pure: no I/O.

Only a trusted-source allowlist is searched (D30); a post counts when its company is known.
The runway never reaches this module (D28): a query holds only a role, a domain and "remote".
"""

import math
import re
from collections.abc import Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import date
from email.utils import parsedate_to_datetime
from enum import StrEnum
from typing import cast
from urllib.parse import urlsplit

from app.domain.domains import domain_key
from app.domain.gap import CustomSkillRef, SkillKey, TargetSkill

SEARCH_GROUPS: tuple[tuple[str, ...], ...] = (
    ("greenhouse.io", "lever.co", "ashbyhq.com"),  # applicant tracking systems
    ("weworkremotely.com", "remotive.com"),  # curated remote boards
    ("wellfound.com", "linkedin.com"),  # job networks
)
"""The allowlist, split into the parallel searches of one market check (D30)."""
ALLOWLIST = tuple(host for group in SEARCH_GROUPS for host in group)
ATS_HOSTS = SEARCH_GROUPS[0]

MAX_RESULTS = 20  # per search
WINDOW_DAYS = 30  # posts older than this are dropped
STALE_AFTER_DAYS = 30  # a snapshot this old is offered a refresh
DEFAULT_MINIMUM_SAMPLE = 20
MIN_MINIMUM_SAMPLE = 10
MAX_MINIMUM_SAMPLE = 50
MINIMUM_ERROR = (
    f"The minimum must be a whole number of posts from {MIN_MINIMUM_SAMPLE}"
    f" to {MAX_MINIMUM_SAMPLE}."
)


@dataclass(frozen=True, slots=True)
class PostSearch:
    """One Tavily search of a market check: what the search seam is asked for."""

    query: str
    include_domains: tuple[str, ...]
    time_range: str = "month"
    filter_by_published_date: bool = True  # drop results outside the month, or with no date
    max_results: int = MAX_RESULTS
    search_depth: str = "basic"


@dataclass(frozen=True, slots=True)
class Post:
    """A kept job post. `text` (title and snippet) is read for skills and never stored."""

    company: str
    title: str
    site: str
    published: date | None
    url: str
    skills: frozenset[SkillKey] = frozenset()
    text: str = field(default="", compare=False)


def encode_skill(skill: SkillKey) -> str:
    """A skill as stored in JSON: `12` for a graph skill, `c3` for a custom skill."""
    return f"c{skill.id}" if isinstance(skill, CustomSkillRef) else str(skill)


def decode_skill(token: str) -> SkillKey:
    return CustomSkillRef(int(token[1:])) if token.startswith("c") else int(token)


def percent(count: int, posts: int) -> int:
    """The share of `posts` that `count` is, in whole percent (0 without posts)."""
    return round(100 * count / posts) if posts else 0


def skill_counts(posts: Iterable[Post]) -> dict[SkillKey, int]:
    """How many posts name each skill: a post counts once per skill."""
    counts: dict[SkillKey, int] = {}
    for post in posts:
        for skill in post.skills:
            counts[skill] = counts.get(skill, 0) + 1
    return counts


# --- Which results are posts ---------------------------------------------------------------

_SITE_SUFFIX = re.compile(
    r"\s*[|\-–—]\s*(we work remotely|remotive|wellfound|angellist|linkedin)\s*$",  # noqa: RUF001
    re.IGNORECASE,
)
_ATS_PREFIX = "Job Application for "
_NOT_A_COMPANY = frozenset({"embed", "jobs", "job", "careers"})


def kept_posts(results: Iterable[object], *, min_score: float, today: date) -> list[Post]:
    """The job posts among Tavily `results`, in this order: score at least `min_score`;
    published within the last month (an undated one is kept: Tavily already filtered by
    published date); company identified; one post per company and title."""
    posts: dict[tuple[str, str], Post] = {}
    for item in results:
        if not isinstance(item, Mapping):
            continue
        found = cast(Mapping[str, object], item)
        score = found.get("score")
        if not isinstance(score, int | float) or score < min_score:
            continue
        published = _published(found.get("published_date"))
        if published is not None and (today - published).days > WINDOW_DAYS:
            continue
        url, title = found.get("url"), found.get("title")
        if not (isinstance(url, str) and isinstance(title, str)):
            continue
        if urlsplit(url).scheme not in ("http", "https"):  # it becomes a link on the page
            continue
        if (parsed := _company_and_title(url, title)) is None:
            continue
        company, post_title = parsed
        key = (company.casefold(), " ".join(post_title.split()).casefold())
        content = found.get("content")
        text = f"{title} {content if isinstance(content, str) else ''}"
        posts.setdefault(key, Post(company, post_title, _site(url), published, url, text=text))
    return list(posts.values())


def _published(raw: object) -> date | None:
    if not isinstance(raw, str):
        return None
    try:
        return date.fromisoformat(raw[:10])
    except ValueError:
        pass
    try:
        return parsedate_to_datetime(raw).date()
    except (TypeError, ValueError):
        return None


def _host(url: str) -> str:
    return (urlsplit(url).hostname or "").removeprefix("www.")


def _site(url: str) -> str:
    host = _host(url)
    return next(
        (allowed for allowed in ALLOWLIST if host == allowed or host.endswith("." + allowed)), host
    )


def _company_and_title(url: str, title: str) -> tuple[str, str] | None:
    """(company, title) of a post, or None when the company is unknown: an ATS URL names it
    in its first path segment, a board title says "Title at Company" or "Company hiring
    Title" (a trailing site name is dropped)."""
    title = _SITE_SUFFIX.sub("", " ".join(title.split()))
    if _site(url) in ATS_HOSTS:
        segments = [segment for segment in urlsplit(url).path.split("/") if segment]
        if not segments or segments[0].casefold() in _NOT_A_COMPANY:
            return None
        company = segments[0].replace("-", " ").replace("_", " ").title()
        if title.startswith(_ATS_PREFIX):
            title = title.removeprefix(_ATS_PREFIX).rpartition(" at ")[0] or title
        return company, title
    if " hiring " in title:
        company, _, post_title = title.partition(" hiring ")
    else:
        post_title, _, company = title.rpartition(" at ")
    company, post_title = company.strip(), post_title.strip()
    return (company, post_title) if company and post_title else None


# --- Minimum sample ------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class SampleExplanation:
    """Why the minimum is what it is: the 95% margin of a skill seen in half the posts at
    the current minimum, how many posts were found, and the highest minimum they reach."""

    margin_points: int
    found: int
    recommended_minimum: int


def sample_explanation(found: int, minimum: int) -> SampleExplanation:
    margin = 1.96 * math.sqrt(0.25 / minimum) * 100
    recommended = max(MIN_MINIMUM_SAMPLE, min(found, MAX_MINIMUM_SAMPLE))
    return SampleExplanation(round(margin), found, recommended)


# --- Widening ------------------------------------------------------------------------------


class SearchScope(StrEnum):
    TARGET_DOMAIN = "target domain"
    DOMAIN_EXPERIENCE = "domain experience"
    ROLE_ALONE = "role alone"

    def at(self, domain: str | None) -> "SearchStep":
        return SearchStep(self, domain)


@dataclass(frozen=True, slots=True)
class SearchStep:
    """One search of the widening plan: its scope and the domain it names (if any)."""

    scope: SearchScope
    domain: str | None


def search_plan(target_domain: str | None, experience_domain: str | None) -> list[SearchStep]:
    """Target domain, then the developer's domain experience (unless it is the same domain,
    ignoring case and spacing), then the role alone. Without a target domain the role is
    searched alone: nothing narrows a search the developer did not ask to narrow."""
    if target_domain is None:
        return [SearchScope.ROLE_ALONE.at(None)]
    plan = [SearchScope.TARGET_DOMAIN.at(target_domain)]
    if experience_domain and domain_key(experience_domain) != domain_key(target_domain):
        plan.append(SearchScope.DOMAIN_EXPERIENCE.at(experience_domain))
    return [*plan, SearchScope.ROLE_ALONE.at(None)]


@dataclass(frozen=True, slots=True)
class MarketCheck:
    """What one market check found: the search it settled on (`widened` when it is not the
    first of the plan), the query it ran, and the kept posts with their skills."""

    step: SearchStep
    query: str
    widened: bool
    posts: tuple[Post, ...]


def search_query(role: str, domain: str | None) -> str:
    """Only the role, the domain and "remote": nothing else about the developer (D28)."""
    return " ".join(part for part in (role, domain, "remote") if part)


# --- Order ---------------------------------------------------------------------------------


def market_ordered(
    targets: Sequence[TargetSkill], counts: Mapping[SkillKey, int]
) -> list[TargetSkill]:
    """The targets by market demand, most asked for first; equal demand keeps the template's
    order. Priorities are renumbered from 1, so parents still come first in the gap."""
    ranked = sorted(targets, key=lambda target: (-counts.get(target.skill_id, 0), target.priority))
    return [replace(target, priority=rank) for rank, target in enumerate(ranked, start=1)]


# --- Suggestions ---------------------------------------------------------------------------

SUGGESTION_MIN_PERCENT = 20  # a skill is "often asked for" in at least a fifth of the posts
MAX_SUGGESTIONS = 5


@dataclass(frozen=True, slots=True)
class MarketSuggestion:
    """A skill outside the goal that the market's posts often name, with how often."""

    skill: SkillKey
    count: int
    percent: int


def market_suggestions(
    counts: Mapping[SkillKey, int], posts: int, known: Collection[SkillKey]
) -> list[MarketSuggestion]:
    """The skills in at least `SUGGESTION_MIN_PERCENT` of `posts`, most asked for first (at
    most `MAX_SUGGESTIONS`), leaving out the `known` ones: the goal's skills, the ones the
    developer excluded, and the ones already in their profile. Only an offer: nothing here
    changes the gap or the order, and low demand never removes a target skill."""
    offered = [
        MarketSuggestion(skill, count, percent(count, posts))
        for skill, count in counts.items()
        if skill not in known and percent(count, posts) >= SUGGESTION_MIN_PERCENT
    ]
    offered.sort(key=lambda found: (-found.count, encode_skill(found.skill)))
    return offered[:MAX_SUGGESTIONS]
