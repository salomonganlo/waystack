"""Progress: the developer self-reports a step of their roadmap as done.

`Roadmaps.complete` is the one completion write, for self-reports and "done" reviews of
evidence alike; the routes word its `Refusal` and answer 409.

The route re-plans into a new path version with the step done, and answers HTMX with
the recomputed gap view: the path, the progress, the path diff and the next step (or
"Roadmap complete").
"""

from datetime import date

from fastapi import APIRouter, HTTPException, Request, status
from fastapi.responses import HTMLResponse
from sqlmodel import Session, select

from app.api.roadmaps import owned_roadmap, render_gap_view
from app.domain.path import StepStatus
from app.models import PathVersion, Roadmap, Step
from app.roadmaps import Refusal, Roadmaps
from app.web import CurrentRoadmaps, RowId, Today

router = APIRouter(prefix="/roadmaps/{roadmap_id}/steps/{step_id}")

REFUSALS = {
    Refusal.ALREADY_DONE: "That step is already done.",
    Refusal.STALE_STEP: (
        "That step is from an earlier version of your path, so it was not marked done."
        " This is the current version."
    ),
}


def roadmap_step(session: Session, roadmap: Roadmap, step_id: int) -> Step:
    """A step of one of the roadmap's path versions; any other id is "not found"."""
    step = session.exec(
        select(Step)
        .join(PathVersion)
        .where(Step.id == step_id, PathVersion.roadmap_id == roadmap.id)
    ).first()
    if step is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "No such step.")
    return step


@router.post("/completion", response_class=HTMLResponse)
def complete_step(
    request: Request,
    roadmaps: CurrentRoadmaps,
    today: Today,
    roadmap_id: RowId,
    step_id: RowId,
) -> HTMLResponse:
    """Self-report a step of the latest path version as done, raise its skill's level and
    re-plan into a new version; a done step stays as it is.

    A step of an earlier version (or one whose version was replaced meanwhile) is
    refused with 409 and the current version, with nothing changed.
    """
    roadmap = owned_roadmap(roadmaps, roadmap_id)
    step = roadmap_step(roadmaps.session, roadmap, step_id)
    refusal = roadmaps.complete(step, StepStatus.DONE_SELF_REPORTED)
    return render_conflict(request, roadmaps, roadmap, today, refusal)


def render_conflict(
    request: Request,
    roadmaps: Roadmaps,
    roadmap: Roadmap,
    today: date,
    refusal: Refusal | None,
    *,
    page: bool = False,
) -> HTMLResponse:
    """The gap view (the whole `page`, for a plain form post), with the words for `refusal`
    (if any) shown and answered with 409."""
    return render_gap_view(
        request,
        roadmaps,
        roadmap,
        today,
        page=page,
        error=REFUSALS[refusal] if refusal else None,
        error_status=status.HTTP_409_CONFLICT,
    )
