"""Enrichment: the path view asks for the AI's step text, found resources and re-plan
summary of a path version, while a part of it is still to do (D16).

Every re-plan stores its version at once with template text and fallback doc links;
this request, fired by HTMX when the path view loads, adds what the AI makes of it and
answers with the recomputed gap view. A part that failed for now stays to do: the answer
offers a "Retry AI" button and does not ask again by itself, so a failure never loops.
Whether the paid calls may run is not decided here but by `start_enrichment` (D47).
The DB work runs in the threadpool before and after the AI calls, so no connection is
held while they are awaited (D15).
"""

from datetime import date
from typing import Annotated

from fastapi import APIRouter, Form, HTTPException, Request, status
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import HTMLResponse

from app.agent.path_enrichment import Enrichment, enrich_path
from app.api.profile import rated_profile
from app.api.roadmaps import owned_roadmap, render_gap_view
from app.enrichment import StartedEnrichment, start_enrichment, store_enrichment
from app.models import Roadmap
from app.roadmaps import Roadmaps
from app.web import CurrentRoadmaps, Enricher, RowId, Today, release_connection

router = APIRouter(prefix="/roadmaps/{roadmap_id}/versions/{number}")


@router.post("/enrichment", response_class=HTMLResponse)
async def enrich_path_version(
    request: Request,
    roadmaps: CurrentRoadmaps,
    today: Today,
    enricher: Enricher,
    roadmap_id: RowId,
    number: RowId,
    gap_change: Annotated[bool, Form()] = False,
) -> HTMLResponse:
    """Enrich what is still to do of the path version and answer with the gap view: AI
    text for its steps not yet written, resources for those not yet searched, and the
    re-plan summary; each part that fell back shows in the AI unavailable notice. Without
    a claim (the attempts are used up, or another request is at it) nothing is asked. With
    `gap_change` (the version came from a gap change), "What changed" stays under the gap
    form (#192)."""
    roadmap, started = await run_in_threadpool(
        _start, roadmaps, roadmap_id, number, enricher.may_cost
    )
    enrichment = (await enrich_path(started.path, enricher)).value if started else None
    search_on = enricher.search is not None
    return await run_in_threadpool(
        _answer,
        request,
        roadmaps,
        today,
        roadmap,
        number,
        started,
        enrichment,
        search_on,
        gap_change,
    )


def _start(
    roadmaps: Roadmaps, roadmap_id: int, number: int, may_cost: bool
) -> tuple[Roadmap, StartedEnrichment | None]:
    roadmap = owned_roadmap(roadmaps, roadmap_id)
    version = roadmaps.version(roadmap, number)
    if version is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "No such path version.")
    started = start_enrichment(
        roadmaps, roadmap, version, rated_profile(roadmaps), may_cost=may_cost
    )
    release_connection(roadmaps.session)
    return roadmap, started


def _answer(
    request: Request,
    roadmaps: Roadmaps,
    today: date,
    roadmap: Roadmap,
    number: int,
    started: StartedEnrichment | None,
    enrichment: Enrichment | None,
    search_on: bool,
    gap_change: bool,
) -> HTMLResponse:
    """Store the enrichment, if one was made, and render the gap view with the notice
    brought up to date ("What changed" under the gap form after a `gap_change`)."""
    if started is not None and enrichment is not None:
        store_enrichment(roadmaps, started, enrichment, search_on=search_on)
    return render_gap_view(
        request,
        roadmaps,
        roadmap,
        today,
        enriched_version=number,
        out_of_band=True,
        gap_change=gap_change,
    )
