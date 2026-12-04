"""Progress: the developer self-reports a step of their roadmap as done.

The route answers HTMX with the recomputed gap view: the path with the step marked,
the progress, and the next step (or "Roadmap complete").
"""

from fastapi import APIRouter, HTTPException, Request, status
from fastapi.responses import HTMLResponse
from sqlmodel import Session, col, select, update

from app.api.roadmaps import owned_roadmap, render_gap_view
from app.domain.profile import SkillSource
from app.domain.progress import raised_level, self_reported
from app.models import Developer, PathVersion, ProfileSkill, Roadmap, Step
from app.web import CurrentDeveloper, DbSession, Graph, Today

router = APIRouter(prefix="/roadmaps/{roadmap_id}/steps/{step_id}")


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


def _mark_done(session: Session, step: Step) -> bool:
    """Self-report the step, unless it is done already; True when it changed.

    The status is checked in the UPDATE itself, so a concurrent completion counts once.
    """
    done = self_reported(step.status)
    if done is step.status:
        return False
    marked = session.exec(
        update(Step)
        .where(col(Step.id) == step.id, col(Step.status) == step.status)
        .values(status=done)
    )
    return marked.rowcount == 1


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
    """Self-report a step as done and raise its skill's level; a done step stays as it is."""
    roadmap = owned_roadmap(session, developer, roadmap_id)
    step = _roadmap_step(session, roadmap, step_id)
    if _mark_done(session, step):
        _raise_profile_level(session, developer, step)
    session.commit()
    return render_gap_view(request, session, graph, developer, roadmap, today)
