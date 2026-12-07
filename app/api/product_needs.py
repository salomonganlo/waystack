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

from datetime import date
from typing import Annotated

from fastapi import APIRouter, Form, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import HTMLResponse

from app.agent.product_needs import NeedsBrief, rank_product_needs
from app.api.roadmaps import owned_roadmap, render_gap_view
from app.domain.product_needs import Need, PrioritySource
from app.domain.profile import MAX_GOAL_TEXT
from app.llm.failures import AIResult
from app.roadmaps import Roadmaps
from app.web import CurrentRoadmaps, Planner, RowId, Today, release_connection

router = APIRouter(prefix="/roadmaps/{roadmap_id}")

DESCRIPTION_ERROR = f"Describe your project in 1 to {MAX_GOAL_TEXT} characters."


@router.post("/product-needs", response_class=HTMLResponse)
async def refresh_product_needs(
    request: Request,
    roadmaps: CurrentRoadmaps,
    today: Today,
    planner: Planner,
    roadmap_id: RowId,
) -> HTMLResponse:
    """Rank the product needs of a building roadmap again and re-plan against them; answer
    with the product needs panel and the path. Any other goal is not asked."""
    brief = await run_in_threadpool(_needs_brief, roadmaps, roadmap_id)
    result = await rank_product_needs(brief, planner) if brief else None
    return await run_in_threadpool(
        _store_needs, request, roadmaps, today, roadmap_id, brief, result
    )


def _needs_brief(roadmaps: Roadmaps, roadmap_id: int) -> NeedsBrief | None:
    brief = roadmaps.needs_brief(owned_roadmap(roadmaps, roadmap_id))
    release_connection(roadmaps.session)
    return brief


def _store_needs(
    request: Request,
    roadmaps: Roadmaps,
    today: date,
    roadmap_id: int,
    brief: NeedsBrief | None,
    result: AIResult[tuple[Need, ...] | None] | None,
) -> HTMLResponse:
    roadmap = owned_roadmap(roadmaps, roadmap_id)
    if brief is not None and result is not None and result.value is not None:
        roadmaps.store_product_needs(roadmap, brief.description, result.value, today)
    return render_gap_view(
        request,
        roadmaps,
        roadmap,
        today,
        ai_unavailable_reason=result.reason if result else None,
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
    text = " ".join(description.split())
    if roadmap.priority_source is not PrioritySource.PRODUCT_NEEDS:
        return render_gap_view(request, roadmaps, roadmap, today)
    if not text or len(text) > MAX_GOAL_TEXT:
        return render_gap_view(request, roadmaps, roadmap, today, error=DESCRIPTION_ERROR)
    roadmap.project_description = None if text == roadmap.goal_text else text
    roadmaps.session.add(roadmap)
    roadmaps.session.commit()
    return render_gap_view(request, roadmaps, roadmap, today, auto_needs=True)
