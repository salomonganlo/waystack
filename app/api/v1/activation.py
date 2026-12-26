"""JSON API: which of the developer's roadmaps is the active one. `GET /profile` names it,
and each roadmap says whether it is."""

from fastapi import APIRouter
from sqlalchemy.exc import IntegrityError

from app.api.v1.dependencies import ApiRoadmaps, OwnRoadmap
from app.api.v1.goals import RoadmapOut
from app.api.v1.problems import (
    NOT_FOUND,
    ROADMAPS_CHANGED,
    WRITE_PROBLEMS,
    ProblemError,
    problem_responses,
)
from app.goals import roadmap_row

router = APIRouter(prefix="/roadmaps/{roadmap_id}", tags=["Goals and roadmaps"])


@router.post(
    "/activation",
    operation_id="activate_roadmap",
    responses=problem_responses(*WRITE_PROBLEMS, NOT_FOUND, ROADMAPS_CHANGED),
)
def activate_roadmap(roadmaps: ApiRoadmaps, roadmap: OwnRoadmap) -> RoadmapOut:
    """Make this roadmap the active one, in place of the one that was. The others stay as
    they are. Its path follows the profile when it is next read."""
    try:
        roadmaps.activate(roadmap)
    except IntegrityError as exc:  # a concurrent request made another roadmap the active one
        roadmaps.session.rollback()
        raise ProblemError(ROADMAPS_CHANGED, "Try again.") from exc
    return RoadmapOut.of(roadmap_row(roadmaps, roadmap))
