"""Evidence: the developer submits evidence for a step's checkpoint, and it is reviewed.

The route answers HTMX with the recomputed gap view, showing the step's feedback, and a
plain form post (no JavaScript) with the whole roadmap page.
"""

from dataclasses import dataclass
from datetime import date
from typing import Annotated

from fastapi import APIRouter, Form, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import HTMLResponse
from pydantic import ValidationError

from app.agent.evidence_review import Checkpoint, EvidenceReview, review_evidence
from app.api.progress import render_conflict, roadmap_step
from app.api.roadmaps import owned_roadmap, render_gap_view
from app.domain.evidence import EVIDENCE_ERRORS, Evidence, Verdict
from app.domain.path import StepStatus
from app.htmx import is_htmx
from app.llm.failures import AIResult
from app.models import EvidenceSubmission, Roadmap, Step
from app.roadmap_page import EvidenceFeedback
from app.roadmaps import Roadmaps
from app.web import CurrentRoadmaps, Reviewer, RowId, Today, release_connection

router = APIRouter(prefix="/roadmaps/{roadmap_id}/steps/{step_id}")


@dataclass(frozen=True, slots=True)
class _PendingReview:
    """A valid submission for a pending step, ready for the AI review."""

    roadmap: Roadmap
    step: Step
    evidence: Evidence
    checkpoint: Checkpoint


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
    step that is done, or not in the latest version, is refused with 409 and no review.
    The attempt is kept once reviewed, even if the step was replaced meanwhile (409).

    The DB work runs in the threadpool before and after the review, so no write is open
    while the review is awaited (D15)."""
    pending = await run_in_threadpool(
        _pending_review, request, roadmaps, today, roadmap_id, step_id, text, link, ai_use
    )
    if isinstance(pending, HTMLResponse):
        return pending
    evidence = pending.evidence
    result = await review_evidence(
        pending.checkpoint, evidence.text, evidence.link, reviewer, ai_use=evidence.ai_use
    )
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
) -> _PendingReview | HTMLResponse:
    """The submission to review, or the page that answers it without a review."""
    roadmap = owned_roadmap(roadmaps, roadmap_id)
    step = roadmap_step(roadmaps.session, roadmap, step_id)
    assert step.id is not None  # a stored step
    # Only a pending step of the latest version is reviewed: no AI call for the others.
    if refusal := roadmaps.can_complete(step):
        return render_conflict(
            request, roadmaps, roadmap, today, refusal, page=not is_htmx(request)
        )
    try:
        evidence = Evidence.model_validate({"text": text, "link": link, "ai_use": ai_use})
    except ValidationError as exc:
        errors = tuple(dict.fromkeys(EVIDENCE_ERRORS[str(e["loc"][0])] for e in exc.errors()))
        return render_gap_view(
            request,
            roadmaps,
            roadmap,
            today,
            page=not is_htmx(request),
            feedback=EvidenceFeedback(step.id, text, link, ai_use, errors),
        )
    checkpoint = Checkpoint(roadmaps.skill_label(step), step.checkpoint, step.target_level)
    release_connection(roadmaps.session)
    return _PendingReview(roadmap, step, evidence, checkpoint)


def _store_review(
    request: Request,
    roadmaps: Roadmaps,
    today: date,
    pending: _PendingReview,
    result: AIResult[EvidenceReview],
) -> HTMLResponse:
    """Keep the attempt, complete the step on a done verdict, and render the gap view."""
    roadmap, step = pending.roadmap, pending.step
    review = result.value.review
    assert roadmap.id is not None  # a stored roadmap
    roadmaps.session.add(
        EvidenceSubmission.storing(
            roadmap.id, step, pending.evidence, review, link_read=result.value.link_read
        )
    )
    roadmaps.session.commit()  # the attempt is kept whatever happens to the completion
    done = review is not None and review.verdict is Verdict.DONE
    if done and (refusal := roadmaps.complete(step, StepStatus.DONE)):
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
    )
