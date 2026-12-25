"""JSON API: ask the AI for its part of a learning path.

Whether the paid calls may run is decided by `start_enrichment` alone (D47). The DB work
runs in the threadpool before and after the AI calls, so no connection is held while they
are awaited (D15).
"""

from datetime import date

from fastapi import APIRouter
from fastapi.concurrency import run_in_threadpool

from app.agent.path_enrichment import Enrichment, enrich_path
from app.api.v1.ai import AiAnswer, ApiEnricher, model_switch
from app.api.v1.dependencies import ApiRoadmaps, OwnRoadmap
from app.api.v1.paths import PathOut, path_out
from app.api.v1.problems import (
    ENRICHMENT_RUNNING,
    ENRICHMENT_USED_UP,
    NOT_FOUND,
    WRITE_PROBLEMS,
    ProblemError,
    problem_responses,
)
from app.domain.enrichment import EnrichmentState
from app.enrichment import StartedEnrichment, start_enrichment, store_enrichment
from app.models import Roadmap
from app.roadmap_page import attempts_used_up
from app.roadmaps import Roadmaps
from app.skill_profile import rated_profile
from app.web import Today, release_connection

router = APIRouter(prefix="/roadmaps/{roadmap_id}/path", tags=["Learning path"])


class EnrichedPathOut(PathOut, AiAnswer):
    """The path after the AI wrote what it could of it."""


@router.post(
    "/enrichment",
    operation_id="enrich_path",
    responses=problem_responses(*WRITE_PROBLEMS, NOT_FOUND, ENRICHMENT_RUNNING, ENRICHMENT_USED_UP),
)
async def enrich_current_path(
    roadmaps: ApiRoadmaps, roadmap: OwnRoadmap, today: Today, enricher: ApiEnricher
) -> EnrichedPathOut:
    """Have the AI write what is still to do of the current path: the text and resources of
    its steps, and the summary of its last re-plan. The order, the levels and the step IDs
    never change. What the AI could not write keeps its standard text, and `ai_unavailable`
    says why; ask again while `enrichment` is `open`. A path with nothing to do is answered
    as it is.

    A role's market check (`POST .../market`) and a project's product needs (`POST
    .../product-needs`) usually re-plan the path. While `needs_refresh` is true there, call
    them first and this once after, whatever they answer. To show the text sooner, call this
    at the same time, and again when they answer: a step that is written, or being written,
    is not asked for again. While it is being written the answer is the problem
    `enrichment-running`: read the path until its `enrichment` is `open`, then ask."""
    started = await run_in_threadpool(_start, roadmaps, roadmap, enricher.may_cost)
    enrichment = (await enrich_path(started.path, enricher)).value if started else None
    search_on = enricher.search is not None
    return await run_in_threadpool(
        _answer, roadmaps, roadmap, today, started, enrichment, search_on
    )


def _start(roadmaps: Roadmaps, roadmap: Roadmap, may_cost: bool) -> StartedEnrichment | None:
    """The claimed attempt at the current path; None when nothing is left to do."""
    version = roadmaps.current_path(roadmap)
    started = start_enrichment(
        roadmaps, roadmap, version, rated_profile(roadmaps), may_cost=may_cost
    )
    if started is None:
        match roadmaps.enrichment_state(version):
            case EnrichmentState.DONE:
                pass
            case EnrichmentState.USED_UP:
                raise ProblemError(ENRICHMENT_USED_UP, attempts_used_up(version))
            case EnrichmentState.RUNNING | EnrichmentState.OPEN:  # open: it ended just now
                raise ProblemError(ENRICHMENT_RUNNING, "Read the path again in a moment.")
    release_connection(roadmaps.session)
    return started


def _answer(
    roadmaps: Roadmaps,
    roadmap: Roadmap,
    today: date,
    started: StartedEnrichment | None,
    enrichment: Enrichment | None,
    search_on: bool,
) -> EnrichedPathOut:
    """Store the enrichment, if one was made, and answer with the path as it is now."""
    if started is not None and enrichment is not None:
        store_enrichment(roadmaps, started, enrichment, search_on=search_on)
    path = path_out(roadmaps, roadmap, today)
    return EnrichedPathOut(**dict(path), model_switch=model_switch())
