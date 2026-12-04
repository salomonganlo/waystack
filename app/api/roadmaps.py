"""Goals and roadmaps: choose a goal template, then see the roadmap's gap."""

from dataclasses import asdict, dataclass
from typing import Annotated, Any

from fastapi import APIRouter, Form, HTTPException, Request, status
from fastapi.responses import HTMLResponse, RedirectResponse
from sqlalchemy.exc import IntegrityError
from sqlmodel import Session, col, select

from app.domain.gap import CustomSkillRef, GapItem, SkillKey, TargetSkill, compute_gap
from app.domain.profile import Level
from app.domain.skill_graph import SkillGraph
from app.models import CustomSkill, Developer, ProfileSkill, Roadmap, RoadmapTarget
from app.web import CurrentDeveloper, DbSession, GoalTemplates, Graph, get_goal_templates, templates

router = APIRouter(prefix="/roadmaps")


@dataclass(frozen=True, slots=True)
class GapRow:
    """A gap item (or an already covered skill) as the roadmap page shows it."""

    item: GapItem
    label: str


def _active_roadmap(session: Session, developer: Developer) -> Roadmap | None:
    return session.exec(
        select(Roadmap).where(Roadmap.developer_id == developer.id, col(Roadmap.is_active))
    ).first()


def goal_panel(request: Request, session: Session, developer: Developer) -> dict[str, Any]:
    """Context for the goal panel of the profile page: the active roadmap, or the templates."""
    return {
        "active_roadmap": _active_roadmap(session, developer),
        "goal_templates": get_goal_templates(request),
    }


def _profile_levels(session: Session, developer: Developer) -> dict[SkillKey, Level]:
    profile_skills = session.exec(
        select(ProfileSkill).where(ProfileSkill.developer_id == developer.id)
    ).all()
    return {_profile_key(ps): ps.level for ps in profile_skills}


def _profile_key(profile_skill: ProfileSkill) -> SkillKey:
    if profile_skill.skill_id is not None:
        return profile_skill.skill_id
    assert profile_skill.custom_skill_id is not None  # a row is a graph or a custom skill
    return CustomSkillRef(profile_skill.custom_skill_id)


def _label(session: Session, graph: SkillGraph, skill: SkillKey) -> str:
    """A graph skill with its parent path, or a custom skill's name."""
    if isinstance(skill, CustomSkillRef):
        custom_skill = session.get(CustomSkill, skill.id)
        return custom_skill.name if custom_skill else "(unknown skill)"
    return graph.path_label(skill)


@router.post("")
async def choose_goal_template(
    session: DbSession,
    goal_templates: GoalTemplates,
    developer: CurrentDeveloper,
    template_id: Annotated[str, Form()],
) -> RedirectResponse:
    template = goal_templates.get(template_id)
    if template is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "No such goal template.")
    # Switching goals with a roadmap in place is the "multiple roadmaps" ticket.
    already = HTTPException(status.HTTP_409_CONFLICT, "You already have a roadmap.")
    if _active_roadmap(session, developer) is not None:
        raise already
    assert developer.id is not None  # a stored developer
    roadmap = Roadmap(
        developer_id=developer.id,
        goal_type=template.goal_type,
        goal_text=template.name,
        template_id=template.id,
        targets=[RoadmapTarget(**asdict(target)) for target in template.targets],
    )
    session.add(roadmap)
    try:
        session.commit()
    except IntegrityError as exc:  # a concurrent request opened the active roadmap first
        session.rollback()
        raise already from exc
    return RedirectResponse(f"/roadmaps/{roadmap.id}", status_code=status.HTTP_303_SEE_OTHER)


@router.get("/{roadmap_id}", response_class=HTMLResponse)
async def show_roadmap(
    request: Request,
    session: DbSession,
    graph: Graph,
    developer: CurrentDeveloper,
    roadmap_id: int,
) -> HTMLResponse:
    roadmap = session.get(Roadmap, roadmap_id)
    if roadmap is None or roadmap.developer_id != developer.id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "No such roadmap.")
    gap = compute_gap(
        (TargetSkill(t.skill_id, t.level, t.priority) for t in roadmap.targets),
        _profile_levels(session, developer),
        graph,
    )

    def rows(items: tuple[GapItem, ...]) -> list[GapRow]:
        return [GapRow(item, _label(session, graph, item.skill)) for item in items]

    return templates.TemplateResponse(
        request,
        "roadmap.html",
        {
            "developer": developer,
            "roadmap": roadmap,
            "gap_rows": rows(gap.items),
            "covered_rows": rows(gap.covered),
        },
    )
