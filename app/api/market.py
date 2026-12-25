"""Market demand: a role roadmap's snapshot of recent remote job posts (D30).

The search runs in its own request after the page, like the AI enrichment (D16), under the
overall deadline (D17): the page opens with the template priority and the market snapshot
arrives as the market panel and the step order only, swapped out of band (#141). The DB
work runs in the threadpool before and after the search, so no connection is held while it
is awaited (D15). A search that fails leaves the page as it was and shows the AI
unavailable notice.
"""

from collections.abc import Mapping
from datetime import date, datetime
from functools import partial

from fastapi import APIRouter, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import HTMLResponse

from app.agent.market import MarketBrief, check_market, search_failed
from app.api.roadmaps import owned_roadmap, render_gap_view
from app.domain.goal_templates import GoalTemplate
from app.domain.market import MarketCheck
from app.llm.failures import AIResult
from app.roadmaps import Roadmaps
from app.running_checks import (
    Claimed,
    Elsewhere,
    claim_check,
    claimed_or_answered,
    end_check,
    ending_if_it_breaks,
)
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
    gap view. Any other goal is not searched (its path is not ordered by the market). While
    another request makes the same check, this one waits and shows its result."""
    claimed = await claimed_or_answered(
        partial(_claim, roadmaps, templates, roadmap_id),
        market.deadline_seconds,
        request.is_disconnected,
    )
    async with ending_if_it_breaks(roadmaps.session, claimed):
        if isinstance(claimed, Claimed):
            result = await check_market(claimed.brief, market, today)
        else:
            result = claimed.result if claimed else AIResult(None)
        return await run_in_threadpool(
            _store_market, request, roadmaps, today, roadmap_id, claimed, result
        )


def _claim(
    roadmaps: Roadmaps, templates: Mapping[str, GoalTemplate], roadmap_id: int, since: datetime
) -> Claimed[MarketBrief] | Elsewhere | None:
    brief = roadmaps.market_brief(owned_roadmap(roadmaps, roadmap_id), templates)
    claimed = brief and claim_check(
        roadmaps.session, roadmap_id, brief, since, roadmaps.limits.enrichment_lease
    )
    release_connection(roadmaps.session)
    return claimed


def _store_market(
    request: Request,
    roadmaps: Roadmaps,
    today: date,
    roadmap_id: int,
    claimed: Claimed[MarketBrief] | Elsewhere | None,
    result: AIResult[MarketCheck | None],
) -> HTMLResponse:
    roadmap = owned_roadmap(roadmaps, roadmap_id)
    if isinstance(claimed, Claimed):
        if result.value is not None:
            roadmaps.store_market(roadmap, claimed.brief, result.value, today)
        end_check(roadmaps.session, claimed.id, result)
    return render_gap_view(
        request,
        roadmaps,
        roadmap,
        today,
        ai_unavailable_reason=result.reason,
        market_only=True,
        companies_searched=not (isinstance(claimed, Claimed) and search_failed(result)),
    )
