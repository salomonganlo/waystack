"""Enrichment: the path view asks for the AI's step text, found resources and re-plan
summary of a path version, while a part of it is still to do (D16).

Every re-plan stores its version at once with template text and fallback doc links;
this request, fired by HTMX when the path view loads, adds what the AI makes of it and
answers with the recomputed gap view. A part that failed for now stays to do: the answer
offers a "Retry AI" button and does not ask again by itself, so a failure never loops.
The DB work runs in the threadpool before and after the AI calls, so no connection is
held while they are awaited (D15).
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
from app.llm.failures import SEARCH_UNAVAILABLE, UNUSABLE_ANSWER
from app.models import Developer, PathVersion, Roadmap, Step
from app.web import CurrentDeveloper, DbSession, Enricher, Graph, RowId, Today, release_connection

router = APIRouter(prefix="/roadmaps/{roadmap_id}/versions/{number}")


@dataclass(frozen=True, slots=True)
class _PendingEnrichment:
    """A path version, the attempts it had when read, and what the AI is told about it
    (None when nothing is left to do)."""

    roadmap: Roadmap
    version_id: int
    attempts: int
    path: PathBrief | None


@router.post("/enrichment", response_class=HTMLResponse)
async def enrich_path_version(
    request: Request,
    session: DbSession,
    graph: Graph,
    developer: CurrentDeveloper,
    today: Today,
    enricher: Enricher,
    roadmap_id: RowId,
    number: RowId,
) -> HTMLResponse:
    """Enrich what is still to do of the path version and answer with the gap view: AI
    text for its steps not yet written, resources for those not yet searched, and the
    re-plan summary; each part that fell back shows in the AI unavailable notice."""
    pending = await run_in_threadpool(
        _pending_enrichment, session, graph, developer, roadmap_id, number
    )
    enrichment = (await enrich_path(pending.path, enricher)).value if pending.path else None
    return await run_in_threadpool(
        _store_enrichment, request, session, graph, developer, today, pending, enrichment
    )


def _pending_enrichment(
    session: Session, graph: SkillGraph, developer: Developer, roadmap_id: int, number: int
) -> _PendingEnrichment:
    """The version's brief for the AI, if a part of it is still to do."""
    roadmap = owned_roadmap(session, developer, roadmap_id)
    version = path_version(session, roadmap, number)
    if version is None or version.id is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "No such path version.")
    version_id, attempts = version.id, version.enrichment_attempts  # expire on release
    if not version.needs_enrichment:
        return _PendingEnrichment(roadmap, version_id, attempts, None)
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
            if version.summary_source is TextSource.PENDING
        ),
    )
    release_connection(session)
    return _PendingEnrichment(roadmap, version_id, attempts, path)


def _store_enrichment(
    request: Request,
    session: Session,
    graph: SkillGraph,
    developer: Developer,
    today: date,
    pending: _PendingEnrichment,
    enrichment: Enrichment | None,
) -> HTMLResponse:
    """Store the enrichment, unless a concurrent request stored one first, and render the
    gap view with the notice brought up to date.

    Claiming the version's next attempt is the first write, so of two requests only one
    stores. A step takes the AI's text or resources, keeps its fallback for good after an
    unusable answer, or stays to do after any other failure.
    """
    if enrichment is not None:
        # `exec`, not `execute`: SQLModel deprecates the latter.
        claimed = session.exec(
            update(PathVersion)
            .where(
                col(PathVersion.id) == pending.version_id,
                col(PathVersion.enrichment_attempts) == pending.attempts,
            )
            .values(enrichment_attempts=pending.attempts + 1)
        )
        if claimed.rowcount == 1:
            _store(session.get_one(PathVersion, pending.version_id), enrichment)
        session.commit()
    return render_gap_view(
        request, session, graph, developer, pending.roadmap, today, enrichment_notice=True
    )


def _store(version: PathVersion, enrichment: Enrichment) -> None:
    for step in version.steps:
        if step.text_source is TextSource.PENDING:
            if text := enrichment.texts.get(step.position):
                step.store_text(text)
            elif enrichment.text_final:
                step.store_text(None)
        if step.resources_source is TextSource.PENDING:
            if links := enrichment.resources.get(step.position):
                step.store_resources(links)
            elif step.position in enrichment.no_resources:
                step.store_resources(None)
    if version.summary_source is TextSource.PENDING:
        if enrichment.summary:
            version.summary, version.summary_source = enrichment.summary, TextSource.AI
        elif enrichment.summary_final:
            version.summary_source = TextSource.FALLBACK
    reasons = (*enrichment.failures, *_kept_fallbacks(version))
    version.ai_unavailable_reason = "; ".join(dict.fromkeys(reasons)) or None


def _kept_fallbacks(version: PathVersion) -> list[str]:
    """Why the version still shows a fallback kept for good from an earlier attempt."""
    steps = version.steps
    unusable = version.summary_source is TextSource.FALLBACK or any(
        step.text_source is TextSource.FALLBACK for step in steps
    )
    no_links = any(step.resources_source is TextSource.FALLBACK for step in steps)
    return [UNUSABLE_ANSWER] * unusable + [SEARCH_UNAVAILABLE] * no_links
