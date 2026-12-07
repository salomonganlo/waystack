"""The market check: Tavily Search of recent remote job posts on the allowlist, kept and
counted by skill with the shared matcher (D30). No LLM in this slice.

A check is a few parallel searches (one per group of allowed hosts); when the target
domain gives fewer posts than the minimum it widens to domain experience, then to the
role alone. Any failure (no key, outage switch, timeout, error) is the "search unavailable"
fallback: the caller keeps the template priority. Query text is only role, domain and
"remote": nothing about the developer's runway ever reaches a search (D28).
"""

import asyncio
import logging
from collections.abc import Mapping
from dataclasses import dataclass, replace
from datetime import date
from typing import cast

from app.domain.enrichment import SearchFailed
from app.domain.gap import SkillKey
from app.domain.market import (
    SEARCH_GROUPS,
    MarketCheck,
    Post,
    PostSearch,
    SearchStep,
    kept_posts,
    search_plan,
    search_query,
)
from app.domain.skill_matcher import SkillMatcher
from app.llm.deadline import DEFAULT_DEADLINE_SECONDS, overall_deadline, within_deadline
from app.llm.failures import SEARCH_UNAVAILABLE, AIFailure, AIResult
from app.llm.tavily import SearchPosts

logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class MarketContext:
    """What a market check needs besides the roadmap: the search seam (None without a
    Tavily key), the outage switch, the timeouts and the score setting."""

    search: SearchPosts | None
    outage: bool = False
    search_timeout_seconds: float = 5.0
    deadline_seconds: float = DEFAULT_DEADLINE_SECONDS
    min_score: float = 0.5


@dataclass(frozen=True, slots=True)
class MarketBrief:
    """What a check is asked about: the role, the domains to search, the minimum sample
    and the skills to count. Plain data: no runway, no profile."""

    role: str
    target_domain: str | None
    experience_domain: str | None
    minimum: int
    skill_names: Mapping[SkillKey, str]


async def check_market(
    brief: MarketBrief, context: MarketContext, today: date
) -> AIResult[MarketCheck | None]:
    """The market check, or the fallback (None) with "search unavailable"."""
    unavailable = AIResult(None, AIFailure(SEARCH_UNAVAILABLE, final=False))
    if context.outage or context.search is None:
        return unavailable
    try:
        async with overall_deadline(context.deadline_seconds):
            return AIResult(await _widening_search(brief, context, context.search, today))
    except Exception as error:  # failed this time: the template priority, for now
        # The class name only: Tavily's message may quote the request.
        logger.warning("Market search fell back (%s)", type(error).__name__)
        return unavailable


async def _widening_search(
    brief: MarketBrief, context: MarketContext, search: SearchPosts, today: date
) -> MarketCheck:
    """Search the plan's steps in turn until one keeps enough posts; none does: the last,
    the widest, stands."""
    matcher = SkillMatcher(brief.skill_names)
    plan = search_plan(brief.target_domain, brief.experience_domain)
    for index, step in enumerate(plan):
        posts = await _posts_for(brief, step, context, search, matcher, today)
        if len(posts) >= brief.minimum or step is plan[-1]:
            return MarketCheck(step, search_query(brief.role, step.domain), index > 0, tuple(posts))
    raise AssertionError("a search plan always ends with the role alone")  # pragma: no cover


async def _posts_for(
    brief: MarketBrief,
    step: SearchStep,
    context: MarketContext,
    search: SearchPosts,
    matcher: SkillMatcher,
    today: date,
) -> list[Post]:
    """The kept posts of one step: the allowlist's groups searched in parallel."""
    query = search_query(brief.role, step.domain)

    async def one(hosts: tuple[str, ...]) -> list[object]:
        async with within_deadline(context.search_timeout_seconds):
            return _results(await search(PostSearch(query, hosts)))

    async with asyncio.TaskGroup() as group:
        tasks = [group.create_task(one(hosts)) for hosts in SEARCH_GROUPS]
    results = [result for task in tasks for result in task.result()]
    posts = kept_posts(results, min_score=context.min_score, today=today)
    return [replace(post, skills=matcher.find(post.text), text="") for post in posts]


def _results(response: object) -> list[object]:
    """The results of a raw Tavily Search response; `SearchFailed` for an error object or
    anything else that is not a response."""
    if not isinstance(response, Mapping) or "error" in response:
        raise SearchFailed("the search answered with an error")
    results = cast(Mapping[str, object], response).get("results")
    if not isinstance(results, list):
        raise SearchFailed("the search answered with no results list")
    return cast(list[object], results)
