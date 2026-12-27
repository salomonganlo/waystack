"""JSON API: the market demand of a role roadmap, and its target companies.

What was found last stays readable without searching again, and without a search key. Only
`POST /market` searches: the database work runs in the threadpool before and after it, and
holds no connection while it is awaited (D15).
"""

from collections.abc import Callable, Iterable
from datetime import date, datetime
from functools import partial
from typing import Annotated, Self

from fastapi import APIRouter, Depends, Request, Response, status
from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel, ConfigDict, Field

from app.agent.market import MarketBrief, check_market, search_failed
from app.api.v1.ai import (
    AiAnswer,
    ApiMarketer,
    MarketSearch,
    ai_unavailable,
    model_switch,
)
from app.api.v1.dependencies import ApiRoadmaps, OwnRoadmap
from app.api.v1.problems import (
    NO_MARKET,
    NOT_FOUND,
    ROADMAPS_CHANGED,
    TOO_MANY_TARGET_COMPANIES,
    WRITE_PROBLEMS,
    ProblemError,
    checked,
    problem_responses,
)
from app.api.v1.schemas import RequestModel, SkillRef
from app.domain.domains import MAX_DOMAIN_NAME, optional_domain
from app.domain.gap import CustomSkillRef, SkillKey
from app.domain.market import (
    MAX_MINIMUM_SAMPLE,
    MIN_MINIMUM_SAMPLE,
    MarketCheck,
    NewSkill,
    Post,
    SearchScope,
)
from app.domain.target_companies import (
    MAX_COMPANY_NAME,
    checked_board,
    checked_company_name,
    company_key,
    shared_domain,
)
from app.llm.failures import AIResult
from app.models import Roadmap
from app.roadmap_page import (
    CompanyRow,
    CompanyStatus,
    MarketView,
    NeedRow,
    SuggestionRow,
    company_rows,
    market_panel,
    suggestion_rows,
)
from app.roadmap_settings import set_market_minimum
from app.roadmaps import Roadmaps
from app.running_checks import (
    Claimed,
    Elsewhere,
    claim_check,
    claimed_or_answered,
    end_check,
    ending_if_it_breaks,
)
from app.web import GoalTemplates, RowId, Today, release_connection


def market_roadmap(
    roadmaps: ApiRoadmaps, roadmap: OwnRoadmap, goal_templates: GoalTemplates
) -> Roadmap:
    """The roadmap of the URL, if its goal is one the job market is searched for."""
    if roadmaps.market_role(roadmap, goal_templates) is None:
        raise ProblemError(
            NO_MARKET, "The job market is searched only for a goal to get a job, by its role."
        )
    return roadmap


MarketRoadmap = Annotated[Roadmap, Depends(market_roadmap)]

router = APIRouter(
    prefix="/roadmaps/{roadmap_id}",
    tags=["Market demand"],
    responses=problem_responses(NOT_FOUND, NO_MARKET),
)


class SuggestedSkill(BaseModel):
    """A skill outside the goal, only offered. With neither ID it is a new custom skill, to
    add by its name."""

    name: str = Field(description="From job posts or the AI: show it as plain text.")
    skill_id: int | None
    custom_skill_id: int | None

    @classmethod
    def named(cls, row: SuggestionRow | NeedRow) -> Self:
        match row.skill:
            case NewSkill():
                return cls(name=row.name, skill_id=None, custom_skill_id=None)
            case CustomSkillRef(id=custom_skill_id):
                return cls(name=row.name, skill_id=None, custom_skill_id=custom_skill_id)
            case int(skill_id):
                return cls(name=row.name, skill_id=skill_id, custom_skill_id=None)


class MarketSuggestionOut(BaseModel):
    """A skill outside the goal that job posts often ask for."""

    skill: SuggestedSkill
    posts: int = Field(description="Posts that list it.")
    percent: int = Field(description="Its demand as a share of the posts.")
    companies: list[str] = Field(description="The target companies that ask for it.")


class JobPostOut(BaseModel):
    """A recent remote job post. Its texts come from the web: show them as plain text."""

    company: str
    title: str
    site: str
    published: date | None
    url: str

    @classmethod
    def of(cls, post: Post) -> Self:
        return cls(
            company=post.company,
            title=post.title,
            site=post.site,
            published=post.published,
            url=post.url,
        )


class SkillDemandOut(BaseModel):
    """How often the posts ask for a skill of the goal."""

    skill: SkillRef
    required: int = Field(description="Posts that ask for it as a must.")
    nice_to_have: int
    demand: float = Field(description="Required counts 1, nice to have one half.")
    percent: int = Field(description="The demand as a share of the posts.")


class MarketSnapshotOut(BaseModel):
    """What the last market check found."""

    taken_on: date
    age_days: int
    is_old: bool = Field(description="Old enough to offer a new check.")
    query: str = Field(description="What was searched.")
    scope: SearchScope
    target_domain: str | None = Field(description="The target domain the check was for.")
    widened: bool = Field(description="The first search gave too few posts.")
    orders_path: bool = Field(description="Whether it has enough posts to order the path.")
    notice: str | None = Field(
        description="In words: too few posts, or a widened search. Nothing failed."
    )
    margin_points: int = Field(
        description="The 95% margin of a skill seen in half of `minimum_posts` posts."
    )
    highest_minimum: int = Field(description="The highest minimum these posts would reach.")
    skills: list[SkillDemandOut] = Field(description="Of the goal, most asked for first.")
    posts: list[JobPostOut]

    @classmethod
    def of(cls, view: MarketView, label: Callable[[SkillKey], str]) -> Self:
        snapshot = view.snapshot
        return cls(
            taken_on=snapshot.taken_on,
            age_days=view.age_days,
            is_old=view.refresh_offered,
            query=snapshot.query,
            scope=snapshot.scope,
            target_domain=snapshot.target_domain,
            widened=snapshot.widened,
            orders_path=view.orders,
            notice=view.notice,
            margin_points=view.explanation.margin_points,
            highest_minimum=view.explanation.recommended_minimum,
            skills=[
                SkillDemandOut(
                    skill=SkillRef.of(share.skill, label),
                    required=share.required,
                    nice_to_have=share.nice,
                    demand=share.count,
                    percent=share.percent,
                )
                for share in view.shares
            ],
            posts=[JobPostOut.of(post) for post in view.posts],
        )


class CompanySkillOut(BaseModel):
    """A skill a target company asks for."""

    skill: SkillRef
    posts: int


class TargetCompanyOut(BaseModel):
    """A company the developer would like to work for. It never sets the path's order."""

    id: int
    name: str
    domain: str | None
    board: str | None = Field(description="The key of its job board, if one was given.")
    status: CompanyStatus = Field(
        description="`pending`: not searched yet; `failed`: its search failed; `none`:"
        " searched, no current posts found."
    )
    posts: list[JobPostOut]
    skills: list[CompanySkillOut] = Field(description="Most asked for first.")

    @classmethod
    def of(cls, row: CompanyRow, label: Callable[[SkillKey], str]) -> Self:
        company = row.company
        assert company.id is not None  # a stored company
        return cls(
            id=company.id,
            name=company.name,
            domain=company.domain,
            board=company.board,
            status=row.status,
            posts=[JobPostOut.of(post) for post in row.posts],
            skills=[
                CompanySkillOut(skill=SkillRef.of(asked.skill, label), posts=asked.posts)
                for asked in row.skills
            ],
        )


class MarketOut(BaseModel):
    """The job market as a role roadmap's path follows it."""

    search_on: bool = Field(
        description="Whether the server can search job posts (it needs a key): a setting, not"
        " a failure."
    )
    needs_refresh: bool = Field(
        description="No snapshot yet, or one for another target domain or without a target"
        " company added since."
    )
    target_domain: str | None = Field(
        description="The roadmap's target domain, which the next check searches for."
    )
    minimum_posts: int = Field(description="Fewest posts for the market to order the path.")
    minimum_is_default: bool
    snapshot: MarketSnapshotOut | None
    suggestions: list[MarketSuggestionOut]
    target_companies: list[TargetCompanyOut]
    shared_domain: str | None = Field(
        description="A domain several target companies share, to suggest as target domain."
    )


class MarketCheckOut(MarketOut, AiAnswer):
    """The market after a check. One that failed leaves the snapshot and the path as they
    were."""


def _company_rows(
    roadmaps: Roadmaps, roadmap: Roadmap, *, companies_searched: bool = True
) -> tuple[list[CompanyRow], Callable[[SkillKey], str]]:
    """The roadmap's target companies with what the snapshot has of each, and the labels of
    the skills they ask for."""
    companies = roadmaps.target_companies(roadmap)
    snapshot = roadmaps.market_snapshot(roadmap)
    groups = snapshot.searched_company_groups(companies) if snapshot else []
    label = roadmaps.labeller(
        skill for group in groups for post in group.posts for skill in post.skills | post.nice
    )
    return company_rows(companies, groups if companies_searched else None, label), label


def _companies_out(roadmaps: Roadmaps, roadmap: Roadmap) -> list[TargetCompanyOut]:
    rows, label = _company_rows(roadmaps, roadmap)
    return [TargetCompanyOut.of(row, label) for row in rows]


def _market_out(
    roadmaps: Roadmaps,
    roadmap: Roadmap,
    today: date,
    *,
    search_on: bool,
    companies_searched: bool = True,
) -> MarketOut:
    gap = roadmaps.gap(roadmap)
    items = [*gap.items, *gap.covered]
    snapshot = roadmaps.market_snapshot(roadmap)
    rows, company_label = _company_rows(roadmaps, roadmap, companies_searched=companies_searched)
    companies = [row.company for row in rows]
    found = roadmaps.market_suggestions(roadmap, gap, companies)
    label = roadmaps.labeller(
        [
            *(item.skill for item in items),
            *(offer.skill for offer in found if not isinstance(offer.skill, NewSkill)),
        ]
    )
    panel = market_panel(
        roadmap,
        snapshot,
        roadmaps.market_posts(snapshot) if snapshot else (),
        roadmaps.market_minimum(roadmap),
        items,
        label,
        today,
        searchable=True,
        search_on=search_on,
        new_companies=any(row.status is CompanyStatus.PENDING for row in rows),
    )
    assert panel is not None  # searchable
    return MarketOut(
        search_on=panel.search_on,
        needs_refresh=panel.needs_refresh,
        target_domain=roadmap.target_domain,
        minimum_posts=panel.minimum,
        minimum_is_default=panel.minimum_is_default,
        snapshot=MarketSnapshotOut.of(panel.view, label) if panel.view else None,
        suggestions=_suggestions_out(suggestion_rows(found, roadmaps.graph, label)),
        target_companies=[TargetCompanyOut.of(row, company_label) for row in rows],
        shared_domain=shared_domain(
            (company.domain for company in companies), roadmap.target_domain
        ),
    )


def _suggestions_out(rows: Iterable[SuggestionRow]) -> list[MarketSuggestionOut]:
    return [
        MarketSuggestionOut(
            skill=SuggestedSkill.named(row),
            posts=row.count,
            percent=row.percent,
            companies=list(row.companies),
        )
        for row in rows
    ]


@router.get("/market", operation_id="get_market")
def get_market(
    roadmaps: ApiRoadmaps, roadmap: MarketRoadmap, today: Today, search: MarketSearch
) -> MarketOut:
    """The last market snapshot with the target companies. Nothing is searched."""
    return _market_out(roadmaps, roadmap, today, search_on=search is not None)


def _claim(
    roadmaps: Roadmaps, roadmap: Roadmap, goal_templates: GoalTemplates, since: datetime
) -> Claimed[MarketBrief] | Elsewhere:
    brief = roadmaps.market_brief(roadmap, goal_templates)
    assert brief is not None  # a `MarketRoadmap` has a role
    assert roadmap.id is not None  # a stored roadmap
    claimed = claim_check(
        roadmaps.session, roadmap.id, brief, since, roadmaps.limits.enrichment_lease
    )
    release_connection(roadmaps.session)
    return claimed


def _store(
    roadmaps: Roadmaps,
    roadmap: Roadmap,
    today: date,
    claimed: Claimed[MarketBrief] | Elsewhere | None,
    result: AIResult[MarketCheck | None],
    *,
    search_on: bool,
) -> MarketCheckOut:
    if isinstance(claimed, Claimed):
        if result.value is not None:
            roadmaps.store_market(roadmap, claimed.brief, result.value, today)
        end_check(roadmaps.session, claimed.id, result)
    market = _market_out(
        roadmaps,
        roadmap,
        today,
        search_on=search_on,
        companies_searched=not (isinstance(claimed, Claimed) and search_failed(result)),
    )
    return MarketCheckOut(
        **dict(market), ai_unavailable=ai_unavailable(result), model_switch=model_switch()
    )


@router.post("/market", operation_id="refresh_market", responses=problem_responses(*WRITE_PROBLEMS))
async def refresh_market(
    request: Request,
    roadmaps: ApiRoadmaps,
    roadmap: MarketRoadmap,
    goal_templates: GoalTemplates,
    today: Today,
    marketer: ApiMarketer,
) -> MarketCheckOut:
    """Search recent job posts for the role and the target companies, and re-plan the path
    against them. Without a search key nothing is searched and nothing changes. When the
    target domain changes during the search, its result is dropped: the market still
    `needs_refresh`, for the new domain. Sent again while the same check runs, it waits and
    answers with that check's result. The new path version keeps the text the AI wrote;
    `POST .../path/enrichment` writes the rest, best asked after this."""
    claimed = await claimed_or_answered(
        partial(_claim, roadmaps, roadmap, goal_templates),
        marketer.deadline_seconds,
        request.is_disconnected,
    )
    async with ending_if_it_breaks(roadmaps.session, claimed):
        if isinstance(claimed, Claimed):
            result = await check_market(claimed.brief, marketer, today)
        else:
            result = claimed.result if claimed else AIResult(None)
        search_on = marketer.search is not None
        return await run_in_threadpool(
            _store, roadmaps, roadmap, today, claimed, result, search_on=search_on
        )


class MarketMinimum(RequestModel):
    """The fewest job posts the market needs to order the path."""

    posts: int = Field(strict=True, ge=MIN_MINIMUM_SAMPLE, le=MAX_MINIMUM_SAMPLE, examples=[20])


@router.put(
    "/market/minimum",
    operation_id="set_market_minimum",
    responses=problem_responses(*WRITE_PROBLEMS),
)
def change_market_minimum(
    roadmaps: ApiRoadmaps,
    roadmap: MarketRoadmap,
    today: Today,
    search: MarketSearch,
    minimum: MarketMinimum,
) -> MarketOut:
    """Change the minimum sample. The path follows when it is next read."""
    set_market_minimum(roadmaps, roadmap, minimum.posts)
    return _market_out(roadmaps, roadmap, today, search_on=search is not None)


class NewTargetCompany(RequestModel):
    """A company to search job posts of, with what the developer knows of it."""

    model_config = ConfigDict(
        json_schema_extra={
            "examples": [
                {
                    "name": "CareLink",
                    "domain": "healthtech",
                    "board": "boards.greenhouse.io/carelink",
                }
            ]
        }
    )

    name: str = Field(description=f"1 to {MAX_COMPANY_NAME} characters.")
    domain: str | None = Field(default=None, description=f"Up to {MAX_DOMAIN_NAME} characters.")
    board: str | None = Field(
        default=None, description="The address of its job board, or the board's name."
    )


@router.get("/target-companies", operation_id="list_target_companies")
def list_target_companies(roadmaps: ApiRoadmaps, roadmap: MarketRoadmap) -> list[TargetCompanyOut]:
    """The roadmap's target companies, in the order they were added."""
    return _companies_out(roadmaps, roadmap)


@router.post(
    "/target-companies",
    operation_id="add_target_company",
    status_code=status.HTTP_201_CREATED,
    responses={
        status.HTTP_200_OK: {
            "model": TargetCompanyOut,
            "description": "The company was named already: it is kept as it is",
        },
        **problem_responses(*WRITE_PROBLEMS, TOO_MANY_TARGET_COMPANIES, ROADMAPS_CHANGED),
    },
)
def add_target_company(
    roadmaps: ApiRoadmaps, roadmap: MarketRoadmap, new: NewTargetCompany, response: Response
) -> TargetCompanyOut:
    """Name a target company, at most five. Nothing is searched: the market then
    `needs_refresh`."""
    name = checked("body.name", checked_company_name, new.name)
    domain = checked("body.domain", optional_domain, new.domain or "")
    board = checked("body.board", checked_board, new.board or "")
    key = company_key(name)
    if any(company.name_key == key for company in roadmaps.target_companies(roadmap)):
        response.status_code = status.HTTP_200_OK
    if error := roadmaps.add_target_company(roadmap, name, domain, board):
        raise ProblemError(TOO_MANY_TARGET_COMPANIES, error)
    for company in _companies_out(roadmaps, roadmap):
        if company_key(company.name) == key:
            return company
    raise ProblemError(ROADMAPS_CHANGED, "Another request just removed this company.")


@router.delete(
    "/target-companies/{company_id}",
    operation_id="remove_target_company",
    status_code=status.HTTP_204_NO_CONTENT,
    responses=problem_responses(*WRITE_PROBLEMS),
)
def remove_target_company(roadmaps: ApiRoadmaps, roadmap: MarketRoadmap, company_id: RowId) -> None:
    """Remove a target company, with its job posts."""
    if not roadmaps.remove_target_company(roadmap, company_id):
        raise ProblemError(NOT_FOUND, "No such target company.")
