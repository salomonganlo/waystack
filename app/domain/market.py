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

from pydantic import BaseModel, Field

from app.domain.domains import domain_key
from app.domain.gap import CustomSkillRef, SkillKey, TargetSkill
from app.domain.safe_input import is_storable, web_address
from app.domain.skill_graph import skill_name_key
from app.domain.skill_matcher import SkillMatcher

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
    include_raw_content: str | None = "text"  # the page text the LLM reads (#109)


@dataclass(frozen=True, slots=True)
class Post:
    """A kept job post. `text` (title and snippet) is read for skills and never stored."""

    company: str
    title: str
    site: str
    published: date | None
    url: str
    skills: frozenset[SkillKey] = frozenset()  # asked for: required (or found by keyword)
    nice: frozenset[SkillKey] = frozenset()  # asked for as nice to have (LLM reading only)
    candidates: tuple[str, ...] = ()  # required names the graph does not know (#109, #156)
    nice_candidates: tuple[str, ...] = ()  # the same, asked for as nice to have
    text: str = field(default="", compare=False)  # title and snippet: the keyword fallback
    page: str = field(default="", compare=False)  # Tavily raw content: what the LLM reads
    score: float = field(default=0.0, compare=False)  # Tavily's relevance score of the result


MAX_POST_SKILLS = 60


class Requirement(StrEnum):
    REQUIRED = "required"
    NICE_TO_HAVE = "nice_to_have"


class PostSkill(BaseModel):
    """One skill a job post asks for, as the post names it."""

    name: str = Field(max_length=100, description="The skill's name, as the post words it.")
    requirement: Requirement = Field(
        description="required when the post asks for it as a must; else nice_to_have."
    )


class PostSkills(BaseModel):
    """The LLM's reading of one job post: the skills it asks for."""

    skills: list[PostSkill] = Field(max_length=MAX_POST_SKILLS)


def encode_skill(skill: SkillKey) -> str:
    """A skill as stored in JSON: `12` for a graph skill, `c3` for a custom skill."""
    return f"c{skill.id}" if isinstance(skill, CustomSkillRef) else str(skill)


def decode_skill(token: str) -> SkillKey:
    return CustomSkillRef(int(token[1:])) if token.startswith("c") else int(token)


def percent(count: float, posts: int) -> int:
    """The share of `posts` that `count` is, in whole percent (0 without posts)."""
    return round(100 * count / posts) if posts else 0


NICE_WEIGHT = 0.5


def required_counts(posts: Iterable[Post]) -> dict[SkillKey, int]:
    """How many posts ask for each skill as a must (or name it, counted by keyword)."""
    counts: dict[SkillKey, int] = {}
    for post in posts:
        for skill in post.skills:
            counts[skill] = counts.get(skill, 0) + 1
    return counts


def nice_counts(posts: Iterable[Post]) -> dict[SkillKey, int]:
    """How many posts ask for each skill as nice to have."""
    counts: dict[SkillKey, int] = {}
    for post in posts:
        for skill in post.nice - post.skills:  # required wins
            counts[skill] = counts.get(skill, 0) + 1
    return counts


def mention_counts(posts: Iterable[Post]) -> dict[SkillKey, int]:
    """How many posts list each skill, required or nice to have: a real number of posts."""
    counts: dict[SkillKey, int] = {}
    for post in posts:
        for skill in post.skills | post.nice:
            counts[skill] = counts.get(skill, 0) + 1
    return counts


def skill_counts(posts: Iterable[Post]) -> dict[SkillKey, float]:
    """The demand for each skill: a post counts once per skill, required as 1, nice to have
    as one half."""
    posts = list(posts)
    demand = {skill: float(count) for skill, count in required_counts(posts).items()}
    for skill, count in nice_counts(posts).items():
        demand[skill] = demand.get(skill, 0.0) + NICE_WEIGHT * count
    return demand


@dataclass(frozen=True, slots=True)
class PostReading:
    """A checked reading of one post: the skills of the graph it asks for, and the other
    names (candidates for market suggestions, never counted)."""

    required: frozenset[SkillKey]
    nice: frozenset[SkillKey]
    candidates: tuple[str, ...]  # asked for as required
    nice_candidates: tuple[str, ...]  # asked for as nice to have


MAX_CANDIDATES = 10
MAX_CANDIDATE_LENGTH = 60


def validated_reading(answer: PostSkills, matcher: SkillMatcher) -> PostReading:
    """`answer` checked against the skills `matcher` knows. A skill listed twice counts
    once, as required if either says so. A name no skill answers to is a candidate, once
    per spelling (required wins), short and few: it is LLM output from a web page."""
    required: set[SkillKey] = set()
    nice: set[SkillKey] = set()
    candidates: dict[str, tuple[str, bool]] = {}  # casefolded name: (name, required)
    for item in answer.skills:
        name = " ".join(item.name.split())
        is_required = item.requirement is Requirement.REQUIRED
        if keys := matcher.resolve(name):
            (required if is_required else nice).update(keys)
        elif name and len(name) <= MAX_CANDIDATE_LENGTH:
            first, was_required = candidates.get(name.casefold(), (name, False))
            candidates[name.casefold()] = (first, was_required or is_required)
    kept = list(candidates.values())[:MAX_CANDIDATES]
    return PostReading(
        frozenset(required),
        frozenset(nice - required),
        tuple(name for name, is_required in kept if is_required),
        tuple(name for name, is_required in kept if not is_required),
    )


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
        if not is_storable(url + title):
            continue
        if web_address(url) is None:  # it becomes a link on the page
            continue
        if (parsed := _company_and_title(url, title)) is None:
            continue
        company, post_title = parsed
        key = (company.casefold(), " ".join(post_title.split()).casefold())
        content = found.get("content")
        text = f"{title} {content if isinstance(content, str) else ''}"
        raw = found.get("raw_content")
        page = raw if isinstance(raw, str) else ""
        posts.setdefault(
            key,
            Post(
                company, post_title, _site(url), published, url, text=text, page=page, score=score
            ),
        )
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
    except (TypeError, ValueError, OverflowError):  # the last: a zone of a million hours
        return None


def _host(url: str) -> str:
    return (urlsplit(url).hostname or "").removeprefix("www.")


def _site(url: str) -> str:
    host = _host(url)
    return next(
        (allowed for allowed in ALLOWLIST if host == allowed or host.endswith("." + allowed)), host
    )


def _board_segment(url: str) -> str | None:
    """The first path segment of an ATS URL, which names the company's board; None when
    there is none, or it is a page of the ATS itself ("embed", "jobs")."""
    segments = [segment for segment in urlsplit(url).path.split("/") if segment]
    if not segments or segments[0].casefold() in _NOT_A_COMPANY:
        return None
    return segments[0]


def ats_board(url: str) -> str | None:
    """The company board `url` names, as its posts' URLs do; None off the ATS hosts or
    when it names no board."""
    if web_address(url) is None or _site(url) not in ATS_HOSTS:
        return None
    return _board_segment(url)


def _company_and_title(url: str, title: str) -> tuple[str, str] | None:
    """(company, title) of a post, or None when the company is unknown: an ATS URL names it
    in its first path segment, a board title says "Title at Company" or "Company hiring
    Title" (a trailing site name is dropped)."""
    title = _SITE_SUFFIX.sub("", " ".join(title.split()))
    if _site(url) in ATS_HOSTS:
        board = _board_segment(url)
        if board is None:
            return None
        company = board.replace("-", " ").replace("_", " ").title()
        if title.startswith(_ATS_PREFIX):
            title = title.removeprefix(_ATS_PREFIX).rpartition(" at ")[0] or title
        return company, _capped(title)
    if " hiring " in title:
        company, _, post_title = title.partition(" hiring ")
    else:
        post_title, _, company = title.rpartition(" at ")
    company, post_title = company.strip(), post_title.strip()
    return (company, _capped(post_title)) if company and post_title else None


MAX_POST_TITLE = 120  # characters: a title is web text, shown and stored as it is cut


def _capped(title: str) -> str:
    """`title`, cut to `MAX_POST_TITLE` characters with an ellipsis when longer."""
    if len(title) <= MAX_POST_TITLE:
        return title
    return title[: MAX_POST_TITLE - 1].rstrip() + "…"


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
class CompanyPosts:
    """A target company's current posts on its own hiring pages (#111); `failed` when its
    search failed, with the app's own reason if it refused to search (never stored). Shown
    apart from the market's posts: they never set the order."""

    company: str
    posts: tuple[Post, ...] = ()
    failed: bool = False
    refusal: str | None = None


@dataclass(frozen=True, slots=True)
class MarketCheck:
    """What one market check found: the search it settled on (`widened` when it is not the
    first of the plan), the query it ran, and the kept posts with their skills; apart, the
    target companies' posts."""

    step: SearchStep
    query: str
    widened: bool
    posts: tuple[Post, ...]
    companies: tuple[CompanyPosts, ...] = ()


def search_query(role: str, domain: str | None) -> str:
    """Only the role, the domain and "remote": nothing else about the developer (D28)."""
    return " ".join(part for part in (role, domain, "remote") if part)


# --- Order ---------------------------------------------------------------------------------


def weighted_order(
    targets: Sequence[TargetSkill], weights: Mapping[SkillKey, float]
) -> list[TargetSkill]:
    """The targets by weight (market demand, or a product needs rank), heaviest first; equal
    weight keeps the template's order. Priorities are renumbered from 1, so parents still
    come first in the gap."""
    ranked = sorted(targets, key=lambda target: (-weights.get(target.skill_id, 0), target.priority))
    return [replace(target, priority=rank) for rank, target in enumerate(ranked, start=1)]


# --- Suggestions ---------------------------------------------------------------------------

SUGGESTION_MIN_PERCENT = 20  # a skill is "often asked for" in at least a fifth of the posts
MAX_SUGGESTIONS = 5


@dataclass(frozen=True, slots=True)
class NewSkill:
    """A name the LLM read in posts that no graph or custom skill has: offered as a new
    custom skill (#156). Untrusted web text: escaped wherever it is shown, never prompted
    bare."""

    name: str


@dataclass(frozen=True, slots=True)
class MarketSuggestion:
    """A skill outside the goal that the market's posts often name, with how often."""

    skill: SkillKey | NewSkill
    count: int  # posts that list the skill, required or nice to have
    percent: int  # its demand (`skill_counts`) as a share of the posts
    companies: tuple[str, ...] = ()  # the target companies whose posts ask for it (#111)


def whole(demand: float) -> int | float:
    """A demand as the page writes it: a whole number without its ".0"."""
    return int(demand) if demand.is_integer() else demand


def with_candidates_resolved(posts: Iterable[Post], known: Mapping[str, SkillKey]) -> list[Post]:
    """`posts` where a candidate whose `skill_name_key` is a key of `known` (a graph or custom
    skill's) counts as the post asking for that skill, required or nice to have as the post
    said: it is never a new skill."""
    resolved: list[Post] = []
    for post in posts:
        required, nice = set(post.skills), set(post.nice)
        rest: dict[bool, list[str]] = {True: [], False: []}
        for names, found, is_required in (
            (post.candidates, required, True),
            (post.nice_candidates, nice, False),
        ):
            for name in names:
                if (skill := known.get(skill_name_key(name))) is not None:
                    found.add(skill)
                else:
                    rest[is_required].append(name)
        resolved.append(
            replace(
                post,
                skills=frozenset(required),
                nice=frozenset(nice - required),  # required wins
                candidates=tuple(rest[True]),
                nice_candidates=tuple(rest[False]),
            )
        )
    return resolved


@dataclass(frozen=True, slots=True)
class NewSkillDemand:
    """The new skill names of the posts: demand weighed like `skill_counts`, and posts."""

    demand: dict[NewSkill, float]
    mentions: dict[NewSkill, int]


def new_skill_demand(posts: Iterable[Post]) -> NewSkillDemand:
    """The candidates of `posts`, names folded by `skill_name_key` under the first spelling
    seen: a post counts once per name, required as 1, nice to have as `NICE_WEIGHT`
    (required wins). Names too long or blank are left out: they come from untrusted web
    text through the LLM."""
    skills: dict[str, NewSkill] = {}
    demand: dict[NewSkill, float] = {}
    mentions: dict[NewSkill, int] = {}
    for post in posts:
        weights: dict[NewSkill, float] = {}
        listed = [(name, 1.0) for name in post.candidates]
        listed += [(name, NICE_WEIGHT) for name in post.nice_candidates]
        for raw, weight in listed:
            name = " ".join(raw.split())
            if not name or len(name) > MAX_CANDIDATE_LENGTH:
                continue
            skill = skills.setdefault(skill_name_key(name), NewSkill(name))
            weights[skill] = max(weights.get(skill, 0.0), weight)
        for skill, weight in weights.items():
            demand[skill] = demand.get(skill, 0.0) + weight
            mentions[skill] = mentions.get(skill, 0) + 1
    return NewSkillDemand(demand, mentions)


def _rank_key(skill: SkillKey | NewSkill) -> tuple[int, str]:
    """Equal demand: graph and custom skills by id, then new names by name key."""
    if isinstance(skill, NewSkill):
        return (1, skill_name_key(skill.name))
    return (0, encode_skill(skill))


def market_suggestions[Skill: SkillKey | NewSkill](
    demand: Mapping[Skill, float],
    mentions: Mapping[Skill, int],
    posts: int,
    known: Collection[SkillKey],
) -> list[MarketSuggestion]:
    """The skills whose demand (`skill_counts`, and `new_skill_demand` for new names) is at
    least `SUGGESTION_MIN_PERCENT` of `posts`, ranked by it, most asked for first, with the
    number of posts that list each (at most `MAX_SUGGESTIONS`), leaving out the `known`
    ones: the goal's skills, the ones the developer excluded, and the ones already in their
    profile. Only an offer: nothing here changes the gap or the order, and low demand never
    removes a target skill."""
    offered = [
        (MarketSuggestion(skill, mentions.get(skill, 0), percent(weight, posts)), weight)
        for skill, weight in demand.items()
        if skill not in known and percent(weight, posts) >= SUGGESTION_MIN_PERCENT
    ]
    offered.sort(key=lambda item: (-item[1], _rank_key(item[0].skill)))
    return [found for found, _ in offered][:MAX_SUGGESTIONS]


def with_company_suggestions(
    suggestions: Sequence[MarketSuggestion],
    groups: Iterable[CompanyPosts],
    demand: Mapping[SkillKey | NewSkill, float],
    mentions: Mapping[SkillKey | NewSkill, int],
    posts: int,
    known: Collection[SkillKey],
) -> list[MarketSuggestion]:
    """`suggestions` marked with the target companies whose posts ask for each, then the
    other skills those posts ask for (most companies first, at most `MAX_SUGGESTIONS`), with
    the market's count and share. The `known` ones are left out, as in `market_suggestions`.
    Only an offer: target companies never set the order (#111)."""
    askers: dict[SkillKey | NewSkill, list[str]] = {}
    for group in groups:
        for skill in mention_counts(group.posts):
            if skill not in known:
                askers.setdefault(skill, []).append(group.company)
    marked = [replace(found, companies=tuple(askers.pop(found.skill, ()))) for found in suggestions]
    others = sorted(askers.items(), key=lambda item: (-len(item[1]), _rank_key(item[0])))
    return marked + [
        MarketSuggestion(
            skill,
            mentions.get(skill, 0),
            percent(demand.get(skill, 0), posts),
            tuple(companies),
        )
        for skill, companies in others[:MAX_SUGGESTIONS]
    ]
