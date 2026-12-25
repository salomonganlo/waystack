"""Market demand: a role roadmap's snapshot of recent remote job posts (D30).

The search runs in its own request after the page, like the AI enrichment (D16), under the
overall deadline (D17): the page opens with the template priority and the market snapshot
arrives as the market panel and the step order only, swapped out of band (#141). The DB
work runs in the threadpool before and after the search, so no connection is held while it
is awaited (D15). A search that fails leaves the page as it was and shows the AI
unavailable notice.
"""

from collections.abc import Mapping
from datetime import date

from fastapi import APIRouter, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import HTMLResponse

from app.agent.market import MarketBrief, check_market, search_failed
from app.api.roadmaps import owned_roadmap, render_gap_view
from app.domain.goal_templates import GoalTemplate
from app.domain.market import MarketCheck
from app.llm.failures import AIResult
from app.roadmaps import Roadmaps
from app.web import CurrentRoadmaps, GoalTemplates, Marketer, RowId, Today, release_connection

router = APIRouter(prefix="/roadmaps/{roadmap_id}")


@router.post("/market", response_class=HTMLResponse)
async def refresh_market(
    request: Request,
    roadmaps: CurrentRoadmaps,
    today: Today,
    market: Marketer,
    templates: GoalTemplates,
    roadmap_id: RowId,
) -> HTMLResponse:
    """Take a new market snapshot of a role roadmap and re-plan against it; answer with the
    gap view. Any other goal is not searched (its path is not ordered by the market)."""
    brief = await run_in_threadpool(_market_brief, roadmaps, templates, roadmap_id)
    result = await check_market(brief, market, today) if brief else None
    return await run_in_threadpool(
        _store_market, request, roadmaps, today, roadmap_id, brief, result
    )


def _market_brief(
    roadmaps: Roadmaps, templates: Mapping[str, GoalTemplate], roadmap_id: int
) -> MarketBrief | None:
    brief = roadmaps.market_brief(owned_roadmap(roadmaps, roadmap_id), templates)
    release_connection(roadmaps.session)
    return brief


def _store_market(
    request: Request,
    roadmaps: Roadmaps,
    today: date,
    roadmap_id: int,
    brief: MarketBrief | None,
    result: AIResult[MarketCheck | None] | None,
) -> HTMLResponse:
    roadmap = owned_roadmap(roadmaps, roadmap_id)
    if brief is not None and result is not None and result.value is not None:
        roadmaps.store_market(roadmap, brief, result.value, today)
    return render_gap_view(
        request,
        roadmaps,
        roadmap,
        today,
        ai_unavailable_reason=result.reason if result else None,
        market_only=True,
        companies_searched=not search_failed(result),
    )
