"""Product needs: a building roadmap's ranking of what its first working version cannot
ship without (#112).

Like the market check (D30), the ranking runs in its own request after the page (D16),
under the overall deadline (D17), and answers with the product needs panel and the step
list only, swapped out of band. The DB work runs in the threadpool before and after the
call, so no connection is held while it is awaited (D15). A failed call keeps the earlier
ranking (or the template priority) and shows the AI unavailable notice. The project
description can be changed on the page; the ranking then no longer matches it, and the
page asks for a new one.
"""

from datetime import date, datetime
from functools import partial
from typing import Annotated

from fastapi import APIRouter, Form, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import HTMLResponse

from app.agent.product_needs import NeedsBrief, rank_product_needs
from app.api.roadmaps import owned_roadmap, render_gap_view
from app.domain.product_needs import Need, PrioritySource
from app.llm.failures import AIResult
from app.roadmap_settings import set_project_description as save_description
from app.roadmaps import Roadmaps
from app.running_checks import (
    Claimed,
    Elsewhere,
    claim_check,
    claimed_or_answered,
    end_check,
    ending_if_it_breaks,
)
from app.web import CurrentRoadmaps, Planner, RowId, Today, release_connection

router = APIRouter(prefix="/roadmaps/{roadmap_id}")


@router.post("/product-needs", response_class=HTMLResponse)
async def refresh_product_needs(
    request: Request,
    roadmaps: CurrentRoadmaps,
    today: Today,
    planner: Planner,
    roadmap_id: RowId,
) -> HTMLResponse:
    """Rank the product needs of a building roadmap again and re-plan against them; answer
    with the product needs panel and the path. Any other goal is not asked. While another
    request makes the same ranking, this one waits and shows its result."""
    claimed = await claimed_or_answered(
        partial(_claim, roadmaps, roadmap_id), planner.deadline_seconds, request.is_disconnected
    )
    async with ending_if_it_breaks(roadmaps.session, claimed):
        if isinstance(claimed, Claimed):
            result = await rank_product_needs(claimed.brief, planner)
        else:
            result = claimed.result if claimed else AIResult(None)
        return await run_in_threadpool(
            _store_needs, request, roadmaps, today, roadmap_id, claimed, result
        )


def _claim(
    roadmaps: Roadmaps, roadmap_id: int, since: datetime
) -> Claimed[NeedsBrief] | Elsewhere | None:
    brief = roadmaps.needs_brief(owned_roadmap(roadmaps, roadmap_id))
    claimed = brief and claim_check(
        roadmaps.session, roadmap_id, brief, since, roadmaps.limits.enrichment_lease
    )
    release_connection(roadmaps.session)
    return claimed


def _store_needs(
    request: Request,
    roadmaps: Roadmaps,
    today: date,
    roadmap_id: int,
    claimed: Claimed[NeedsBrief] | Elsewhere | None,
    result: AIResult[tuple[Need, ...] | None],
) -> HTMLResponse:
    roadmap = owned_roadmap(roadmaps, roadmap_id)
    if isinstance(claimed, Claimed):
        if result.value is not None:
            roadmaps.store_product_needs(roadmap, claimed.brief.description, result.value, today)
        end_check(roadmaps.session, claimed.id, result)
    return render_gap_view(
        request,
        roadmaps,
        roadmap,
        today,
        ai_unavailable_reason=result.reason,
        needs_only=True,
    )


@router.post("/description", response_class=HTMLResponse)
def set_project_description(
    request: Request,
    roadmaps: CurrentRoadmaps,
    today: Today,
    roadmap_id: RowId,
    description: Annotated[str, Form()] = "",
) -> HTMLResponse:
    """Change what a building roadmap's project is (1 to `MAX_GOAL_TEXT` characters). Its product
    needs no longer match it, so the answer asks for a new ranking by itself."""
    roadmap = owned_roadmap(roadmaps, roadmap_id)
    if roadmap.priority_source is not PrioritySource.PRODUCT_NEEDS:
        return render_gap_view(request, roadmaps, roadmap, today)
    try:
        save_description(roadmaps, roadmap, description)
    except ValueError as exc:
        return render_gap_view(request, roadmaps, roadmap, today, error=str(exc))
    return render_gap_view(request, roadmaps, roadmap, today, auto_needs=True)
