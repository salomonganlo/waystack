"""Evidence: the developer submits evidence for a step's checkpoint, and it is reviewed.

The route answers HTMX with the recomputed gap view, showing the step's feedback, and a
plain form post (no JavaScript) with the whole roadmap page.
"""

from dataclasses import replace
from datetime import date
from functools import partial
from typing import Annotated

from fastapi import APIRouter, Form, Request, status
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import HTMLResponse
from pydantic import ValidationError

from app.agent.evidence_review import EvidenceReview
from app.api.progress import render_conflict, roadmap_step
from app.api.roadmaps import owned_roadmap, render_gap_view
from app.domain.evidence import EVIDENCE_ERRORS
from app.evidence import REVIEW_RUNNING, PendingReview, review, start_review, store_review
from app.htmx import is_htmx
from app.llm.failures import AIResult
from app.roadmap_page import EvidenceFeedback
from app.roadmaps import Refusal, Roadmaps
from app.running_checks import Elsewhere, ending_if_it_breaks
from app.web import CurrentRoadmaps, Reviewer, RowId, Today, release_connection

router = APIRouter(prefix="/roadmaps/{roadmap_id}/steps/{step_id}")


@router.post("/evidence", response_class=HTMLResponse)
async def submit_evidence(
    request: Request,
    roadmaps: CurrentRoadmaps,
    today: Today,
    reviewer: Reviewer,
    roadmap_id: RowId,
    step_id: RowId,
    text: Annotated[str, Form()] = "",
    link: Annotated[str, Form()] = "",
    ai_use: Annotated[str, Form()] = "",
) -> HTMLResponse:
    """Review the evidence for a pending step of the latest path version; a done review
    completes it as `Roadmaps.complete` does. Invalid evidence re-renders with errors; a
    step that is done, or not in the latest version, is refused with 409 and no review; so
    is evidence sent during another review of the roadmap, which stays in its form.
    The attempt is kept once reviewed, even if the step was replaced meanwhile (409).

    The DB work runs in the threadpool before and after the review, so no write is open
    while the review is awaited (D15)."""
    pending = await run_in_threadpool(
        _pending_review, request, roadmaps, today, roadmap_id, step_id, text, link, ai_use
    )
    if isinstance(pending, HTMLResponse):
        return pending
    async with ending_if_it_breaks(roadmaps.session, pending.claim):
        result = await review(pending, reviewer)
        return await run_in_threadpool(_store_review, request, roadmaps, today, pending, result)


def _pending_review(
    request: Request,
    roadmaps: Roadmaps,
    today: date,
    roadmap_id: int,
    step_id: int,
    text: str,
    link: str,
    ai_use: str,
) -> PendingReview | HTMLResponse:
    """The submission to review, or the page that answers it without a review."""
    roadmap = owned_roadmap(roadmaps, roadmap_id)
    step = roadmap_step(roadmaps, roadmap, step_id)
    back_in_the_form = partial(
        render_gap_view, request, roadmaps, roadmap, today, page=not is_htmx(request)
    )
    typed = EvidenceFeedback(step_id, text, link, ai_use)
    try:
        pending = start_review(
            roadmaps, roadmap, step, {"text": text, "link": link, "ai_use": ai_use}
        )
    except ValidationError as exc:
        errors = tuple(dict.fromkeys(EVIDENCE_ERRORS[str(e["loc"][0])] for e in exc.errors()))
        return back_in_the_form(feedback=replace(typed, errors=errors))
    if isinstance(pending, Elsewhere):
        return back_in_the_form(
            feedback=replace(typed, errors=(REVIEW_RUNNING,)),
            error_status=status.HTTP_409_CONFLICT,
        )
    if isinstance(pending, Refusal):
        return render_conflict(
            request, roadmaps, roadmap, today, pending, page=not is_htmx(request)
        )
    release_connection(roadmaps.session)
    return pending


def _store_review(
    request: Request,
    roadmaps: Roadmaps,
    today: date,
    pending: PendingReview,
    result: AIResult[EvidenceReview],
) -> HTMLResponse:
    """Keep the attempt, complete the step on a done verdict, and render the gap view."""
    roadmap, step = pending.roadmap, pending.step
    if refusal := store_review(roadmaps, pending, result):
        return render_conflict(
            request, roadmaps, roadmap, today, refusal, page=not is_htmx(request)
        )
    # Without a verdict: the notice, and the step can still be self-reported.
    # An empty feedback: the step's form comes back blank and unpreserved (#152).
    assert step.id is not None  # a stored step
    return render_gap_view(
        request,
        roadmaps,
        roadmap,
        today,
        page=not is_htmx(request),
        feedback=EvidenceFeedback(step.id),
        ai_unavailable_reason=result.reason,
        review_incomplete=result.value.review is not None,
    )
