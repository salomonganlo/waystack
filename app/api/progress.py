"""Progress: the developer self-reports a step of their roadmap as done.

The route re-plans into a new path version with the step done, and answers HTMX with
the recomputed gap view: the path, the progress, the path diff and the next step (or
"Roadmap complete").
"""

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
from app.domain.profile import SkillSource
from app.domain.progress import raised_level, self_reported
from app.domain.skill_graph import SkillGraph
from app.models import Developer, PathVersion, ProfileSkill, Roadmap, Step
from app.web import CurrentDeveloper, DbSession, Graph, Today

router = APIRouter(prefix="/roadmaps/{roadmap_id}/steps/{step_id}")

ALREADY_DONE = "That step is already done."
STALE_STEP = (
    "That step is from an earlier version of your path, so it was not marked done."
    " This is the current version."
)


def _roadmap_step(session: Session, roadmap: Roadmap, step_id: int) -> Step:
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
) -> bool:
    """Raise the step's level and store the next version with the step done; False, with
    the session rolled back (the level raise too), when a concurrent request wrote a newer
    version or the same profile skill since `latest` was checked."""
    try:
        _raise_profile_level(session, developer, step)
        gap = roadmap_gap(session, graph, developer, roadmap)  # flushes the raise
    except IntegrityError:  # a concurrent completion added the skill to the profile first
        session.rollback()
        return False
    done = {step.position: self_reported(step.status)}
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


@router.post("/completion", response_class=HTMLResponse)
async def complete_step(
    request: Request,
    session: DbSession,
    graph: Graph,
    developer: CurrentDeveloper,
    today: Today,
    roadmap_id: int,
    step_id: int,
) -> HTMLResponse:
    """Self-report a step of the latest path version as done, raise its skill's level and
    re-plan into a new version; a done step stays as it is.

    A step of an earlier version (or one whose version was replaced meanwhile) is
    refused with 409 and the current version, with nothing changed.
    """
    roadmap = owned_roadmap(session, developer, roadmap_id)
    step = _roadmap_step(session, roadmap, step_id)
    latest = latest_version(session, roadmap)
    not_latest = latest is None or step.path_version_id != latest.id
    lost_race = False
    if latest is not None and not not_latest and not step.is_done:
        lost_race = not _complete(session, graph, developer, roadmap, latest, step)
    if not_latest or lost_race:
        return render_gap_view(
            request,
            session,
            graph,
            developer,
            roadmap,
            today,
            error=ALREADY_DONE if _done_in_latest(session, roadmap, step) else STALE_STEP,
            error_status=status.HTTP_409_CONFLICT,
        )
    return render_gap_view(request, session, graph, developer, roadmap, today)
