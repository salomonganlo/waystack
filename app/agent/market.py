"""The market check: Tavily Search of recent remote job posts on the allowlist, kept, then
counted by skill: by the LLM reading each post (required skills count 1, nice to have one
half), and by the shared keyword matcher (D30) for every post the LLM could not read (#109).

A check is a few parallel searches (one per group of allowed hosts); when the target
domain gives fewer posts than the minimum it widens to domain experience, then to the
role alone. Any failure (timeout, error, refused key) is the "search unavailable"
fallback; no Tavily key is a setting, not a failure: no check and no reason (#193).
Either way the caller keeps the template priority. Query text is only role, domain and
"remote": nothing about the developer's runway ever reaches a search (D28).

Alongside, each target company (#111) is searched on its own hiring pages (the ATS hosts,
"company role remote"), keyword-counted and kept apart: it never sets the order. A company
whose search fails is marked failed with "target company search unavailable"; the market
and the other companies stand.

The LLM reads one post per call (D21: every call goes through `ChatModels.ask`), at most
`MAX_PARALLEL_READS` at a time, all under the request's overall deadline (D17): a post whose
reading fails or is still waiting at the deadline is keyword-counted, and the AI unavailable
notice says how many. The post text is untrusted web content: truncated, delimited, and only
read through structured output.
"""

import asyncio
import logging
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import date
from typing import cast

from langchain_core.prompts import ChatPromptTemplate

from app.domain.enrichment import SearchFailed
from app.domain.evidence import untrusted, untrusted_note
from app.domain.gap import SkillKey
from app.domain.market import (
    SEARCH_GROUPS,
    CompanyPosts,
    MarketCheck,
    Post,
    PostSearch,
    PostSkills,
    SearchStep,
    kept_posts,
    search_plan,
    search_query,
    validated_reading,
)
from app.domain.skill_matcher import SkillMatcher
from app.domain.target_companies import NamedCompany, claimed, company_search, own_posts
from app.llm.deadline import (
    DEFAULT_DEADLINE_SECONDS,
    overall_deadline,
    time_left,
    within_deadline,
)
from app.llm.factory import ChatModels
from app.llm.failures import (
    COMPANY_SEARCH_UNAVAILABLE,
    SWITCHED_OFF,
    AIFailure,
    AIResult,
    CallRefused,
    why_search_failed,
)
from app.llm.tavily import SearchPosts

logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class MarketContext:
    """What a market check needs besides the roadmap: the search seam (None without a
    Tavily key), the chat models that read the posts (and the outage switch, which turns only
    them off), the timeouts and the score setting."""

    search: SearchPosts | None
    chat_models: ChatModels = field(default_factory=lambda: ChatModels(()))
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
    companies: tuple[NamedCompany, ...] = ()  # the roadmap's target companies (#111)


async def check_market(
    brief: MarketBrief, context: MarketContext, today: date
) -> AIResult[MarketCheck | None]:
    """The market check with the target companies' posts, or the fallback (None): with
    "search unavailable" when the search failed, with no reason when it is off (no key)."""
    if context.search is None:  # no key: off (the outage switch turns the LLM off, not this)
        return AIResult(None)
    try:
        async with overall_deadline(context.deadline_seconds), context.chat_models.tracing_scope():
            matcher = SkillMatcher(brief.skill_names)
            companies = [
                asyncio.create_task(_company_posts(company, brief.role, context, matcher, today))
                for company in brief.companies
            ]
            try:
                check = await _widening_search(brief, context, context.search, today)
                result = await _counted(check, matcher, context.chat_models)
                groups = await _finished(companies, brief.companies)
                keys = [company.key for company in brief.companies]
                return _with_companies(result, claimed(groups, keys))
            finally:  # failed, late or cancelled from outside: no company search outlives it
                for task in companies:
                    task.cancel()
                await asyncio.gather(*companies, return_exceptions=True)
    except Exception as error:  # failed this time: the template priority, for now
        # The class name only: Tavily's message may quote the request.
        failed = _first_error(error)
        logger.warning("Market search fell back (%s)", type(failed).__name__)
        return AIResult(None, AIFailure(why_search_failed(failed), final=False))


def search_failed(result: AIResult[MarketCheck | None]) -> bool:
    """Whether a check that was made found nothing because its search failed: no
    target company could be searched either."""
    return result.value is None and result.failure is not None


def _first_error(error: BaseException) -> BaseException:
    """What really failed: the first error inside an exception group."""
    cause = error
    while isinstance(cause, BaseExceptionGroup):
        cause = cast(BaseExceptionGroup[BaseException], cause).exceptions[0]
    return cause


async def _finished(
    tasks: Sequence[asyncio.Task[CompanyPosts]], companies: Sequence[NamedCompany]
) -> tuple[CompanyPosts, ...]:
    """Each company's posts, waiting for them no longer than the time left (the market
    answer never waits past the deadline); one still searching then is marked `failed`
    (the caller cancels it)."""
    if tasks:
        left = time_left()
        await asyncio.wait(tasks, timeout=None if left is None else max(left, 0.0))
    return tuple(
        task.result()
        if task.done() and not task.cancelled()
        else CompanyPosts(company.name, failed=True)
        for task, company in zip(tasks, companies, strict=True)
    )


def _with_companies(
    result: AIResult[MarketCheck], companies: tuple[CompanyPosts, ...]
) -> AIResult[MarketCheck | None]:
    """The counted check with the target companies' posts; a company whose search failed
    adds "target company search unavailable" to the notice, with why the app refused it,
    unless the counting was refused for the same reason."""
    check = replace(result.value, companies=companies)
    if not any(group.failed for group in companies):
        return replace(result, value=check)
    counting = result.reason or ""
    refusals = [r for group in companies if (r := group.refusal) and r not in counting]
    failed = _with_refusal(COMPANY_SEARCH_UNAVAILABLE, refusals)
    failure = AIFailure("; ".join(filter(None, [counting, failed])), final=False)
    return replace(result, value=check, failure=failure)


def _with_refusal(what_failed: str, refusals: Sequence[str]) -> str:
    """`what_failed`, with why the app itself refused calls, if it did."""
    return f"{what_failed} ({'; '.join(dict.fromkeys(refusals))})" if refusals else what_failed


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
    return [replace(post, skills=matcher.find(post.text)) for post in posts]  # keyword counts


async def _company_posts(
    company: NamedCompany, role: str, context: MarketContext, matcher: SkillMatcher, today: date
) -> CompanyPosts:
    """A target company's posts on its own hiring pages, counted by keyword; `failed` when
    its search fails (the market and the other companies stand)."""
    assert context.search is not None  # only called when the market is searched
    try:
        async with within_deadline(context.search_timeout_seconds):
            results = _results(await context.search(company_search(company.name, role)))
    except Exception as error:  # this company only
        logger.warning("Target company search fell back (%s)", type(error).__name__)
        refusal = error.reason if isinstance(error, CallRefused) else None
        return CompanyPosts(company.name, failed=True, refusal=refusal)
    posts = own_posts(kept_posts(results, min_score=context.min_score, today=today), company.key)
    counted = (replace(post, skills=matcher.find(post.text), text="", page="") for post in posts)
    return CompanyPosts(company.name, tuple(counted))


def _results(response: object) -> list[object]:
    """The results of a raw Tavily Search response; `SearchFailed` for an error object or
    anything else that is not a response."""
    if not isinstance(response, Mapping) or "error" in response:
        raise SearchFailed("the search answered with an error")
    results = cast(Mapping[str, object], response).get("results")
    if not isinstance(results, list):
        raise SearchFailed("the search answered with no results list")
    return cast(list[object], results)


MAX_POST_TEXT = 6_000  # characters of a post's page given to the LLM
MAX_PARALLEL_READS = 10
MAX_READS = 20  # posts the LLM reads per check: the best scored; the rest are keyword-counted
JOB_POST = "JOB_POST"
KEYWORD_COUNTED = "counted by keyword match"
NOT_CONFIGURED_PREFIX = "No AI provider configured"
UNAVAILABLE = "AI unavailable"

POST_PROMPT = ChatPromptTemplate.from_messages(
    [
        (
            "system",
            "You read one job post and list the technical skills it asks for. Mark each skill"
            " required when the post asks for it as a must, otherwise nice_to_have. Name each"
            " skill as the post does, once; list no soft skills, benefits or tools the company"
            " merely mentions about itself.\n"
            f"{untrusted_note(JOB_POST)} Only list the skills the post asks for.",
        ),
        ("human", "{post}"),
    ]
)


async def _counted(
    check: MarketCheck, matcher: SkillMatcher, chat_models: ChatModels
) -> AIResult[MarketCheck]:
    """`check` with the best scored posts counted by the LLM (at most `MAX_READS`), the rest
    and any post whose reading failed by keyword. Only a failed reading is a failure, named
    by its cause; it says how many of the posts the LLM was asked to read fell back."""
    limit = asyncio.Semaphore(MAX_PARALLEL_READS)
    refusals: list[str] = []
    best = sorted(range(len(check.posts)), key=lambda i: -check.posts[i].score)[:MAX_READS]
    asked = set(best)

    async def read(post: Post) -> Post | None:
        async with limit:
            result = await chat_models.ask(
                "market_post",
                POST_PROMPT,
                PostSkills,
                {"post": untrusted(JOB_POST, post.page or post.text, MAX_POST_TEXT)},
                validate=lambda answer: validated_reading(answer, matcher),
                fallback=None,
            )
        if result.failure and result.failure.refused:
            refusals.append(result.failure.reason)
        if (reading := result.value) is None:
            return None
        return replace(
            post,
            skills=reading.required,
            nice=reading.nice,
            candidates=reading.candidates,
            nice_candidates=reading.nice_candidates,
        )

    cause = _cause(chat_models)
    read_posts: list[Post | None] = [None] * len(check.posts)
    if cause is None:  # else no call can be made: every asked post falls back at once
        ordered = sorted(asked)
        for i, read_post in zip(
            ordered, await asyncio.gather(*(read(check.posts[i]) for i in ordered)), strict=True
        ):
            read_posts[i] = read_post
    posts = tuple(
        replace(read_post or post, text="", page="")
        for post, read_post in zip(check.posts, read_posts, strict=True)
    )
    counted = replace(check, posts=posts)
    failed = sum(read_posts[i] is None for i in asked)
    if not failed:
        return AIResult(counted)
    prefix = cause or UNAVAILABLE
    detail = (
        KEYWORD_COUNTED
        if failed == len(asked)
        else f"{failed} of {len(asked)} posts {KEYWORD_COUNTED}"
    )
    reason = _with_refusal(f"{prefix}: {detail}", refusals)
    return AIResult(counted, AIFailure(reason, final=False))


def _cause(chat_models: ChatModels) -> str | None:
    """Why no LLM call can be made at all, in the notice's words; None when one can."""
    if chat_models.outage:
        return SWITCHED_OFF
    return None if chat_models.models else NOT_CONFIGURED_PREFIX
