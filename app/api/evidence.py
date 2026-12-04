"""Evidence: the developer submits evidence for a step's checkpoint, and it is reviewed.

The route answers HTMX with the recomputed gap view, showing the step's feedback.
"""

from typing import Annotated

from fastapi import APIRouter, Form, Request
from fastapi.responses import HTMLResponse
from pydantic import ValidationError

from app.agent.evidence_review import Checkpoint, review_evidence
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
from app.models import EvidenceSubmission
from app.web import CurrentDeveloper, DbSession, Graph, Reviewer, Today

router = APIRouter(prefix="/roadmaps/{roadmap_id}/steps/{step_id}")


@router.post("/evidence", response_class=HTMLResponse)
async def submit_evidence(
    request: Request,
    session: DbSession,
    graph: Graph,
    developer: CurrentDeveloper,
    today: Today,
    reviewer: Reviewer,
    roadmap_id: int,
    step_id: int,
    text: Annotated[str, Form()] = "",
    link: Annotated[str, Form()] = "",
) -> HTMLResponse:
    """Review the evidence for a pending step of the latest path version; a done review
    completes it as `record_completion` does. Invalid evidence re-renders with errors; a
    step that is done, or not in the latest version, is refused with 409 and no review.
    The attempt is kept once reviewed, even if the step was replaced meanwhile (409)."""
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
    result = await review_evidence(checkpoint, evidence.text, evidence.link, reviewer)
    review = result.value.review
    assert roadmap.id is not None  # a stored roadmap
    session.add(
        EvidenceSubmission.storing(
            roadmap.id, step, evidence, review, link_read=result.value.link_read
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
