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
from typing import Annotated

from fastapi import APIRouter, Form, HTTPException, Request, status
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import HTMLResponse
from sqlalchemy import update
from sqlmodel import col

from app.agent.path_enrichment import Enrichment, PathBrief, StepBrief, enrich_path
from app.api.roadmaps import owned_roadmap, render_gap_view
from app.domain.enrichment import TextSource
from app.domain.follow_ups import FollowUpAnswer
from app.llm.failures import SEARCH_UNAVAILABLE, UNUSABLE_ANSWER
from app.models import PathVersion, Roadmap, Step
from app.roadmap_page import change_rows
from app.roadmaps import Roadmaps
from app.web import CurrentRoadmaps, Enricher, RowId, Today, release_connection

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
    roadmaps: CurrentRoadmaps,
    today: Today,
    enricher: Enricher,
    roadmap_id: RowId,
    number: RowId,
    gap_change: Annotated[bool, Form()] = False,
) -> HTMLResponse:
    """Enrich what is still to do of the path version and answer with the gap view: AI
    text for its steps not yet written, resources for those not yet searched, and the
    re-plan summary; each part that fell back shows in the AI unavailable notice. With
    `gap_change` (the version came from a gap change), "What changed" stays under the gap
    form (#192)."""
    pending = await run_in_threadpool(_pending_enrichment, roadmaps, roadmap_id, number)
    enrichment = (await enrich_path(pending.path, enricher)).value if pending.path else None
    search_on = enricher.search is not None
    return await run_in_threadpool(
        _store_enrichment, request, roadmaps, today, pending, enrichment, search_on, gap_change
    )


def _pending_enrichment(roadmaps: Roadmaps, roadmap_id: int, number: int) -> _PendingEnrichment:
    """The version's brief for the AI, if a part of it is still to do."""
    roadmap = owned_roadmap(roadmaps, roadmap_id)
    version = roadmaps.version(roadmap, number)
    if version is None or version.id is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "No such path version.")
    version_id, attempts = version.id, version.enrichment_attempts  # expire on release
    if not version.needs_enrichment:
        return _PendingEnrichment(roadmap, version_id, attempts, None)
    levels = roadmaps.profile_levels()
    steps, changes = version.steps, version.changes
    label = roadmaps.labeller([*levels, *(s.skill for s in steps), *(c.skill for c in changes)])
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
            for row in change_rows(version, roadmaps.graph, label)
            if version.summary_source is TextSource.PENDING
        ),
    )
    release_connection(roadmaps.session)
    return _PendingEnrichment(roadmap, version_id, attempts, path)


def _store_enrichment(
    request: Request,
    roadmaps: Roadmaps,
    today: date,
    pending: _PendingEnrichment,
    enrichment: Enrichment | None,
    search_on: bool,
    gap_change: bool,
) -> HTMLResponse:
    """Store the enrichment, unless a concurrent request stored one first, and render the
    gap view with the notice brought up to date ("What changed" under the gap form after
    a `gap_change`).

    Claiming the version's next attempt is the first write, so of two requests only one
    stores. A step takes the AI's text or resources, keeps its fallback for good after an
    unusable answer, or stays to do after any other failure. Without a Tavily key
    (`search_on` false) the doc links kept for good are a setting, not a failure (#193).
    """
    session = roadmaps.session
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
            _store(session.get_one(PathVersion, pending.version_id), enrichment, search_on)
        session.commit()
    return render_gap_view(
        request,
        roadmaps,
        pending.roadmap,
        today,
        enrichment_notice=True,
        out_of_band=True,
        gap_change=gap_change,
    )


def _store(version: PathVersion, enrichment: Enrichment, search_on: bool) -> None:
    for step in version.steps:
        if step.text_source is TextSource.PENDING:
            if text := enrichment.texts.get(step.position):
                step.store_text(text)
            elif (failure := enrichment.text_failures.get(step.position)) and failure.final:
                step.store_text(None)
        if step.resources_source is TextSource.PENDING:
            if links := enrichment.resources.get(step.position):
                step.store_resources(links)
            elif step.position in enrichment.no_resources:
                step.store_resources(None)
    summary_failure = enrichment.summary_failure
    if version.summary_source is TextSource.PENDING:
        if enrichment.summary:
            version.summary, version.summary_source = enrichment.summary, TextSource.AI
        elif summary_failure and summary_failure.final:
            version.summary_source = TextSource.FALLBACK
    reasons = (
        _step_text_reason(version.steps, enrichment.text_reasons),
        enrichment.search_failure,
        summary_failure and summary_failure.reason,
        *_kept_fallbacks(version, search_on),
    )
    version.ai_unavailable_reason = "; ".join(dict.fromkeys(filter(None, reasons))) or None


def _step_text_reason(steps: list[Step], reasons: tuple[str, ...]) -> str | None:
    """Why steps show their template text: this attempt's `reasons`, and an unusable
    answer kept for good from any attempt; when only some steps do, how many of all (#184)."""
    kept_for_good = any(step.text_source is TextSource.FALLBACK for step in steps)
    why = tuple(dict.fromkeys((*reasons, *[UNUSABLE_ANSWER] * kept_for_good)))
    if not why:
        return None
    kept = sum(step.text_source is not TextSource.AI for step in steps)
    if kept == len(steps):
        return "; ".join(why)
    return f"{kept} of {len(steps)} steps kept their standard text ({', '.join(why)})"


def _kept_fallbacks(version: PathVersion, search_on: bool) -> list[str]:
    """Why the version still shows a summary or doc links kept for good from an earlier
    attempt; doc links kept without a Tavily key are no failure."""
    no_links = search_on and any(
        step.resources_source is TextSource.FALLBACK for step in version.steps
    )
    unusable = version.summary_source is TextSource.FALLBACK
    return [UNUSABLE_ANSWER] * unusable + [SEARCH_UNAVAILABLE] * no_links
