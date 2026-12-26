"""JSON API: the product needs of a building roadmap, what the first working version of the
project cannot ship without.

Only `POST /product-needs` asks the AI: the database work runs in the threadpool before and
after it, and holds no connection while it is awaited (D15).
"""

from datetime import date, datetime
from functools import partial
from typing import Annotated

from fastapi import APIRouter, Depends, Request
from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel, Field

from app.agent.product_needs import NeedsBrief, rank_product_needs
from app.api.v1.ai import AiAnswer, ApiPlanner, ai_unavailable, model_switch
from app.api.v1.dependencies import ApiRoadmaps, OwnRoadmap
from app.api.v1.market import SuggestedSkill
from app.api.v1.problems import (
    NO_PRODUCT_NEEDS,
    NOT_FOUND,
    WRITE_PROBLEMS,
    ProblemError,
    checked,
    problem_responses,
)
from app.api.v1.schemas import RequestModel, SkillRef
from app.domain.product_needs import Need, PrioritySource
from app.domain.profile import MAX_GOAL_TEXT
from app.llm.failures import AIResult
from app.models import Roadmap
from app.roadmap_page import needs_panel
from app.roadmap_settings import set_project_description
from app.roadmaps import Roadmaps
from app.running_checks import (
    Claimed,
    Elsewhere,
    claim_check,
    claimed_or_answered,
    end_check,
    ending_if_it_breaks,
)
from app.web import Today, release_connection


def building_roadmap(roadmap: OwnRoadmap) -> Roadmap:
    """The roadmap of the URL, if its goal is to build something."""
    if roadmap.priority_source is not PrioritySource.PRODUCT_NEEDS:
        raise ProblemError(NO_PRODUCT_NEEDS, "Only a goal to build something has product needs.")
    return roadmap


BuildingRoadmap = Annotated[Roadmap, Depends(building_roadmap)]

router = APIRouter(
    prefix="/roadmaps/{roadmap_id}/product-needs",
    tags=["Product needs"],
    responses=problem_responses(NOT_FOUND, NO_PRODUCT_NEEDS),
)


class ProductNeedsOut(BaseModel):
    """What the project's first working version cannot ship without."""

    description: str = Field(description="The project, as the AI is asked about it.")
    ranked_for: str | None = Field(
        description="The description the ranking was made for; none before the first one."
    )
    needs_refresh: bool = Field(description="Never ranked, or ranked for another description.")
    ranking: list[SkillRef] = Field(
        description="Skills of the goal, most needed first; empty: the path keeps the goal's"
        " priority."
    )
    suggestions: list[SuggestedSkill] = Field(description="Needed too, outside the goal.")


class ProductNeedsCheckOut(ProductNeedsOut, AiAnswer):
    """The product needs after a new ranking. One that failed leaves the earlier ranking and
    the path as they were."""


def _needs_out(roadmaps: Roadmaps, roadmap: Roadmap) -> ProductNeedsOut:
    view = roadmaps.product_needs_view(roadmap, roadmaps.gap(roadmap))
    assert view is not None  # a `BuildingRoadmap` is ordered by product needs
    label = roadmaps.labeller(view.skills)
    return ProductNeedsOut(
        description=view.description,
        ranked_for=view.ranked_for,
        needs_refresh=view.needs_refresh,
        ranking=[SkillRef.of(skill, label) for skill in view.ranking],
        suggestions=[
            SuggestedSkill.named(row)
            for row in needs_panel(view, roadmaps.graph, label).suggestions
        ],
    )


@router.get("", operation_id="get_product_needs")
def get_product_needs(roadmaps: ApiRoadmaps, roadmap: BuildingRoadmap) -> ProductNeedsOut:
    """The last ranking of the product needs. The AI is not asked."""
    return _needs_out(roadmaps, roadmap)


def _claim(
    roadmaps: Roadmaps, roadmap: Roadmap, since: datetime
) -> Claimed[NeedsBrief] | Elsewhere:
    brief = roadmaps.needs_brief(roadmap)
    assert brief is not None  # a `BuildingRoadmap` is ordered by product needs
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
    claimed: Claimed[NeedsBrief] | Elsewhere | None,
    result: AIResult[tuple[Need, ...] | None],
) -> ProductNeedsCheckOut:
    if isinstance(claimed, Claimed):
        if result.value is not None:
            roadmaps.store_product_needs(roadmap, claimed.brief.description, result.value, today)
        end_check(roadmaps.session, claimed.id, result)
    return ProductNeedsCheckOut(
        **dict(_needs_out(roadmaps, roadmap)),
        ai_unavailable=ai_unavailable(result),
        model_switch=model_switch(),
    )


@router.post("", operation_id="refresh_product_needs", responses=problem_responses(*WRITE_PROBLEMS))
async def refresh_product_needs(
    request: Request,
    roadmaps: ApiRoadmaps,
    roadmap: BuildingRoadmap,
    today: Today,
    planner: ApiPlanner,
) -> ProductNeedsCheckOut:
    """Ask the AI to rank the product needs again, and re-plan the path against them. When
    the description changes meanwhile, the ranking is dropped: `needs_refresh` stays set. Sent
    again while the same ranking runs, it waits and answers with that ranking's result. The
    new path version keeps the text the AI wrote; `POST .../path/enrichment` writes the rest,
    best asked after this."""
    claimed = await claimed_or_answered(
        partial(_claim, roadmaps, roadmap), planner.deadline_seconds, request.is_disconnected
    )
    async with ending_if_it_breaks(roadmaps.session, claimed):
        if isinstance(claimed, Claimed):
            result = await rank_product_needs(claimed.brief, planner)
        else:
            result = claimed.result if claimed else AIResult(None)
        return await run_in_threadpool(_store, roadmaps, roadmap, today, claimed, result)


class ProjectDescription(RequestModel):
    """What the project is."""

    description: str = Field(
        description=f"1 to {MAX_GOAL_TEXT} characters.",
        examples=["A booking app for a clinic, with reminders by text message"],
    )


@router.put(
    "/description",
    operation_id="set_project_description",
    responses=problem_responses(*WRITE_PROBLEMS),
)
def describe_project(
    roadmaps: ApiRoadmaps, roadmap: BuildingRoadmap, project: ProjectDescription
) -> ProductNeedsOut:
    """Change the project description. The AI is not asked: the ranking then
    `needs_refresh`."""
    checked(
        "body.description",
        lambda text: set_project_description(roadmaps, roadmap, text),
        project.description,
    )
    return _needs_out(roadmaps, roadmap)
