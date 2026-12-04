"""Evidence: the developer submits evidence for a step's checkpoint, and it is reviewed.

The route answers HTMX with the recomputed gap view, showing the step's feedback.
"""

from dataclasses import dataclass
from typing import Annotated

from fastapi import APIRouter, Form, Request, status
from fastapi.responses import HTMLResponse
from pydantic import ValidationError

from app.agent.evidence_review import Checkpoint, review_evidence
from app.api.progress import record_completion, roadmap_step
from app.api.roadmaps import owned_roadmap, render_gap_view, skill_label
from app.domain.evidence import EVIDENCE_ERRORS, Evidence, Verdict
from app.domain.path import StepStatus
from app.models import EvidenceSubmission
from app.web import CurrentDeveloper, DbSession, Graph, Reviewer, Today

router = APIRouter(prefix="/roadmaps/{roadmap_id}/steps/{step_id}")


@dataclass(frozen=True, slots=True)
class EvidenceFeedback:
    """What the evidence form of one step shows after a submission."""

    step_id: int
    text: str = ""
    link: str = ""
    errors: tuple[str, ...] = ()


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
    """Review the evidence for a step's checkpoint; invalid evidence re-renders with errors."""
    roadmap = owned_roadmap(session, developer, roadmap_id)
    step = roadmap_step(session, roadmap, step_id)
    assert step.id is not None  # a stored step
    if step.is_done:  # nothing left to review
        return render_gap_view(request, session, graph, developer, roadmap, today)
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
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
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
    if review is not None and review.verdict is Verdict.DONE:
        record_completion(session, developer, step, StepStatus.DONE)
    session.commit()
    if result.ai_available:
        return render_gap_view(request, session, graph, developer, roadmap, today)
    return render_gap_view(  # no verdict: the notice, and the step can be self-reported
        request,
        session,
        graph,
        developer,
        roadmap,
        today,
        ai_unavailable=True,
        ai_unavailable_reason=result.reason,
        ai_notice_oob=True,
    )
