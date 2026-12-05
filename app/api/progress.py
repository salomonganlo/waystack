"""Progress: the developer self-reports a step of their roadmap as done.

`record_completion` is the one completion write, for self-reports and "done" reviews of
evidence alike, and `refusal` the one check of the step against the latest version.

The route re-plans into a new path version with the step done, and answers HTMX with
the recomputed gap view: the path, the progress, the path diff and the next step (or
"Roadmap complete").
"""

from datetime import date

from fastapi import APIRouter, HTTPException, Request, status
from fastapi.responses import HTMLResponse
from sqlalchemy.exc import IntegrityError
from sqlmodel import Session, col, select

from app.api.roadmaps import (
    latest_version,
    owned_roadmap,
    render_gap_view,
    replanned,
    roadmap_gap,
)
from app.domain.path import StepStatus
from app.domain.profile import SkillSource
from app.domain.progress import completed, raised_level
from app.domain.skill_graph import SkillGraph
from app.models import Developer, PathVersion, ProfileSkill, Roadmap, Step
from app.web import CurrentDeveloper, DbSession, Graph, RowId, Today

router = APIRouter(prefix="/roadmaps/{roadmap_id}/steps/{step_id}")

ALREADY_DONE = "That step is already done."
STALE_STEP = (
    "That step is from an earlier version of your path, so it was not marked done."
    " This is the current version."
)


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


def _raise_profile_level(session: Session, developer: Developer, step: Step) -> None:
    """Raise the step's skill in the profile to its target level, adding it if missing;
    a higher level, the years and the source of an existing skill are kept."""
    assert developer.id is not None  # a stored developer
    same_skill = (
        col(ProfileSkill.skill_id) == step.skill_id
        if step.skill_id is not None
        else col(ProfileSkill.custom_skill_id) == step.custom_skill_id
    )
    profile_skill = session.exec(
        select(ProfileSkill).where(ProfileSkill.developer_id == developer.id, same_skill)
    ).first()
    if profile_skill is None:
        profile_skill = ProfileSkill(
            developer_id=developer.id,
            skill_id=step.skill_id,
            custom_skill_id=step.custom_skill_id,
            level=step.target_level,
            years=0,
            source=SkillSource.PROGRESS,
        )
    else:
        profile_skill.level = raised_level(profile_skill.level, step.target_level)
    session.add(profile_skill)


def _complete(
    session: Session,
    graph: SkillGraph,
    developer: Developer,
    roadmap: Roadmap,
    latest: PathVersion,
    step: Step,
    how: StepStatus,
) -> bool:
    """Raise the step's level and store the next version with the step done `how` (a
    "done" review, or self-reported); False, with the session rolled back (the level
    raise too), when a concurrent request wrote a newer version or the same profile skill
    since `latest` was checked."""
    try:
        _raise_profile_level(session, developer, step)
        gap = roadmap_gap(session, graph, developer, roadmap)  # flushes the raise
    except IntegrityError:  # a concurrent completion added the skill to the profile first
        session.rollback()
        return False
    done = {step.position: completed(step.status, how)}
    return replanned(session, graph, roadmap, gap, based_on=latest, done=done) is not None


def _done_in_latest(session: Session, roadmap: Roadmap, step: Step) -> bool:
    """The latest version has the step's skill done, at its target level or above."""
    latest = latest_version(session, roadmap)
    return latest is not None and any(
        done.is_done
        and done.skill == step.skill
        and done.target_level.rank >= step.target_level.rank
        for done in latest.steps
    )


def refusal(session: Session, roadmap: Roadmap, step: Step) -> str | None:
    """Why the step cannot be completed now: it is not in the latest path version (done
    there already, or from an earlier version); None when it can."""
    latest = latest_version(session, roadmap)
    if latest is not None and step.path_version_id == latest.id:
        return None
    return ALREADY_DONE if _done_in_latest(session, roadmap, step) else STALE_STEP


def record_completion(
    session: Session,
    graph: SkillGraph,
    developer: Developer,
    roadmap: Roadmap,
    step: Step,
    how: StepStatus,
) -> str | None:
    """Complete the step `how` (a "done" review, or self-reported): raise its level and
    re-plan into the next path version, with the step checked against the latest version
    inside the write. None once done (or done already); otherwise why not, for a 409.

    The one completion write: self-reports and "done" reviews of evidence both come here.
    """
    latest = latest_version(session, roadmap)
    if latest is None or step.path_version_id != latest.id:
        return refusal(session, roadmap, step)
    if step.is_done or _complete(session, graph, developer, roadmap, latest, step, how):
        return None
    return refusal(session, roadmap, step) or STALE_STEP  # lost a race


@router.post("/completion", response_class=HTMLResponse)
def complete_step(
    request: Request,
    session: DbSession,
    graph: Graph,
    developer: CurrentDeveloper,
    today: Today,
    roadmap_id: RowId,
    step_id: RowId,
) -> HTMLResponse:
    """Self-report a step of the latest path version as done, raise its skill's level and
    re-plan into a new version; a done step stays as it is.

    A step of an earlier version (or one whose version was replaced meanwhile) is
    refused with 409 and the current version, with nothing changed.
    """
    roadmap = owned_roadmap(session, developer, roadmap_id)
    step = roadmap_step(session, roadmap, step_id)
    error = record_completion(
        session, graph, developer, roadmap, step, StepStatus.DONE_SELF_REPORTED
    )
    return render_conflict(request, session, graph, developer, roadmap, today, error)


def render_conflict(
    request: Request,
    session: Session,
    graph: SkillGraph,
    developer: Developer,
    roadmap: Roadmap,
    today: date,
    error: str | None,
) -> HTMLResponse:
    """The gap view, with `error` (if any) shown and answered with 409."""
    return render_gap_view(
        request,
        session,
        graph,
        developer,
        roadmap,
        today,
        error=error,
        error_status=status.HTTP_409_CONFLICT,
    )
