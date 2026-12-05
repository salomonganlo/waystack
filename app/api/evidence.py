"""Evidence: the developer submits evidence for a step's checkpoint, and it is reviewed.

The route answers HTMX with the recomputed gap view, showing the step's feedback.
"""

from dataclasses import dataclass
from datetime import date
from typing import Annotated

from fastapi import APIRouter, Form, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import HTMLResponse
from pydantic import ValidationError
from sqlmodel import Session

from app.agent.evidence_review import Checkpoint, EvidenceReview, review_evidence
from app.api.progress import (
    ALREADY_DONE,
    record_completion,
    refusal,
    render_conflict,
    roadmap_step,
)
from app.api.roadmaps import EvidenceFeedback, owned_roadmap, render_gap_view, skill_label
from app.domain.evidence import EVIDENCE_ERRORS, Evidence, Verdict
from app.domain.path import StepStatus
from app.domain.skill_graph import SkillGraph
from app.llm.failures import AIResult
from app.models import Developer, EvidenceSubmission, Roadmap, Step
from app.web import CurrentDeveloper, DbSession, Graph, Reviewer, RowId, Today, release_connection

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
    session: DbSession,
    graph: Graph,
    developer: CurrentDeveloper,
    today: Today,
    reviewer: Reviewer,
    roadmap_id: RowId,
    step_id: RowId,
    text: Annotated[str, Form()] = "",
    link: Annotated[str, Form()] = "",
) -> HTMLResponse:
    """Review the evidence for a pending step of the latest path version; a done review
    completes it as `record_completion` does. Invalid evidence re-renders with errors; a
    step that is done, or not in the latest version, is refused with 409 and no review.
    The attempt is kept once reviewed, even if the step was replaced meanwhile (409).

    The DB work runs in the threadpool before and after the review, so no write is open
    while the review is awaited (D15)."""
    pending = await run_in_threadpool(
        _pending_review, request, session, graph, developer, today, roadmap_id, step_id, text, link
    )
    if isinstance(pending, HTMLResponse):
        return pending
    evidence = pending.evidence
    result = await review_evidence(pending.checkpoint, evidence.text, evidence.link, reviewer)
    return await run_in_threadpool(
        _store_review, request, session, graph, developer, today, pending, result
    )


def _pending_review(
    request: Request,
    session: Session,
    graph: SkillGraph,
    developer: Developer,
    today: date,
    roadmap_id: int,
    step_id: int,
    text: str,
    link: str,
) -> _PendingReview | HTMLResponse:
    """The submission to review, or the page that answers it without a review."""
    roadmap = owned_roadmap(session, developer, roadmap_id)
    step = roadmap_step(session, roadmap, step_id)
    assert step.id is not None  # a stored step
    # Only a pending step of the latest version is reviewed: no AI call for the others.
    if error := refusal(session, roadmap, step) or (ALREADY_DONE if step.is_done else None):
        return render_conflict(request, session, graph, developer, roadmap, today, error)
    try:
        evidence = Evidence.model_validate({"text": text, "link": link})
    except ValidationError as exc:
        errors = tuple(dict.fromkeys(EVIDENCE_ERRORS[str(e["loc"][0])] for e in exc.errors()))
        return render_gap_view(
            request,
            session,
            graph,
            developer,
            roadmap,
            today,
            feedback=EvidenceFeedback(step.id, text, link, errors),
        )
    checkpoint = Checkpoint(skill_label(session, graph, step), step.checkpoint, step.target_level)
    release_connection(session)
    return _PendingReview(roadmap, step, evidence, checkpoint)


def _store_review(
    request: Request,
    session: Session,
    graph: SkillGraph,
    developer: Developer,
    today: date,
    pending: _PendingReview,
    result: AIResult[EvidenceReview],
) -> HTMLResponse:
    """Keep the attempt, complete the step on a done verdict, and render the gap view."""
    roadmap, step = pending.roadmap, pending.step
    review = result.value.review
    assert roadmap.id is not None  # a stored roadmap
    session.add(
        EvidenceSubmission.storing(
            roadmap.id, step, pending.evidence, review, link_read=result.value.link_read
        )
    )
    session.commit()  # the attempt is kept whatever happens to the completion
    done = review is not None and review.verdict is Verdict.DONE
    if done and (
        error := record_completion(session, graph, developer, roadmap, step, StepStatus.DONE)
    ):
        return render_conflict(request, session, graph, developer, roadmap, today, error)
    # Without a verdict: the notice, and the step can still be self-reported.
    return render_gap_view(
        request, session, graph, developer, roadmap, today, ai_unavailable_reason=result.reason
    )
