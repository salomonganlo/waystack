"""Enrichment: the path view asks, once per path version, for the AI's step text, found
resources and re-plan summary (D16).

Every re-plan stores its version at once with template text and official-docs links;
this request, fired by HTMX when the path view loads, adds what the AI makes of it and
answers with the recomputed gap view. The DB work runs in the threadpool before and after
the AI calls, so no connection is held while they are awaited (D15).
"""

from dataclasses import dataclass
from datetime import date

from fastapi import APIRouter, HTTPException, Request, status
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import HTMLResponse
from sqlalchemy import update
from sqlmodel import Session, col

from app.agent.path_enrichment import Enrichment, PathBrief, StepBrief, enrich_path
from app.api.roadmaps import (
    change_rows,
    labeller,
    owned_roadmap,
    path_version,
    profile_levels,
    render_gap_view,
)
from app.domain.enrichment import TextSource
from app.domain.follow_ups import FollowUpAnswer
from app.domain.skill_graph import SkillGraph
from app.llm.failures import AIResult
from app.models import Developer, PathVersion, Roadmap, Step
from app.web import CurrentDeveloper, DbSession, Enricher, Graph, Today, release_connection

router = APIRouter(prefix="/roadmaps/{roadmap_id}/versions/{number}")


@dataclass(frozen=True, slots=True)
class _PendingEnrichment:
    """A path version not enriched yet, and what the AI is told about it."""

    roadmap: Roadmap
    version_id: int
    path: PathBrief


@router.post("/enrichment", response_class=HTMLResponse)
async def enrich_path_version(
    request: Request,
    session: DbSession,
    graph: Graph,
    developer: CurrentDeveloper,
    today: Today,
    enricher: Enricher,
    roadmap_id: int,
    number: int,
) -> HTMLResponse:
    """Enrich the path version, unless done already, and answer with the gap view: AI
    text for its steps not yet written, resources for those not yet searched, and the
    re-plan summary; each part that fell back shows in the AI unavailable notice."""
    pending = await run_in_threadpool(
        _pending_enrichment, session, graph, developer, roadmap_id, number
    )
    if isinstance(pending, Roadmap):  # enriched already: nothing to ask
        return await run_in_threadpool(
            render_gap_view, request, session, graph, developer, pending, today
        )
    result = await enrich_path(pending.path, enricher)
    return await run_in_threadpool(
        _store_enrichment, request, session, graph, developer, today, pending, result
    )


def _pending_enrichment(
    session: Session, graph: SkillGraph, developer: Developer, roadmap_id: int, number: int
) -> _PendingEnrichment | Roadmap:
    """The version's brief for the AI, or its roadmap alone when already enriched."""
    roadmap = owned_roadmap(session, developer, roadmap_id)
    version = path_version(session, roadmap, number)
    if version is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "No such path version.")
    if version.enriched:
        return roadmap
    version_id = version.id  # read now: it expires with the transaction
    assert version_id is not None  # a stored version
    levels = profile_levels(session, developer)
    steps, changes = version.steps, version.changes
    label = labeller(
        session, graph, [*levels, *(s.skill for s in steps), *(c.skill for c in changes)]
    )
    to_write = [step for step in steps if step.text_source is TextSource.PENDING]
    to_search = [step for step in steps if step.resources_source is TextSource.PENDING]

    def brief(step: Step) -> StepBrief:
        return StepBrief(step.position, label(step.skill), step.current_level, step.target_level)

    path = PathBrief(
        goal_text=roadmap.goal_text,
        goal_type=roadmap.goal_type,
        preferred_format=roadmap.preferred_format,
        profile=tuple((label(skill), level) for skill, level in levels.items()),
        follow_up_answers=tuple(FollowUpAnswer(f.question, f.answer) for f in roadmap.follow_ups),
        to_write=tuple(map(brief, to_write)),
        to_search=tuple(map(brief, to_search)),
        changes=tuple(
            f"{row.change.kind}: {row.label} ({row.change.target_level}), {row.reason}"
            for row in change_rows(version, graph, label)
        ),
    )
    release_connection(session)
    return _PendingEnrichment(roadmap, version_id, path)


def _store_enrichment(
    request: Request,
    session: Session,
    graph: SkillGraph,
    developer: Developer,
    today: date,
    pending: _PendingEnrichment,
    result: AIResult[Enrichment],
) -> HTMLResponse:
    """Store the enrichment, unless a concurrent request stored one first, and render the
    gap view with the notice when a part fell back.

    Claiming the version is the first write, so of two requests only one stores; each
    step takes the AI's text or resources, or keeps its fallback, where still pending.
    """
    enrichment = result.value
    claimed = session.exec(
        update(PathVersion)
        .where(col(PathVersion.id) == pending.version_id, ~col(PathVersion.enriched))
        .values(enriched=True, summary=enrichment.summary, ai_unavailable_reason=result.reason)
    )
    if claimed.rowcount:
        version = session.get_one(PathVersion, pending.version_id)
        for step in version.steps:
            if step.text_source is TextSource.PENDING:
                step.store_text(enrichment.texts.get(step.position))
            if step.resources_source is TextSource.PENDING:
                step.store_resources(enrichment.resources.get(step.position))
    session.commit()
    return render_gap_view(
        request,
        session,
        graph,
        developer,
        pending.roadmap,
        today,
        ai_unavailable_reason=result.reason,
    )
