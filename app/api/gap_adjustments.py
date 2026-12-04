"""Gap adjustments: the developer excludes, adds or undoes skills in a roadmap's gap.

Each change is stored as a gap adjustment of the roadmap; every route answers HTMX with
the recomputed gap view. A refused change re-renders it with a message and status 422.
"""

from typing import Annotated

from fastapi import APIRouter, Form, HTTPException, Request, status
from fastapi.responses import HTMLResponse
from sqlmodel import Session

from app.api.profile import ProfileError, custom_skill_named
from app.api.roadmaps import owned_roadmap, render_gap_view, roadmap_gap
from app.domain import gap
from app.domain.profile import Level
from app.domain.skill_graph import SkillGraph
from app.models import GapAdjustment
from app.web import CurrentDeveloper, DbSession, Graph, Today

router = APIRouter(prefix="/roadmaps/{roadmap_id}")

LEVEL_ERROR = "Choose a target level: Beginner, Intermediate, Advanced or Expert."


def _target_level(raw: str) -> Level:
    try:
        return Level(raw)
    except ValueError as exc:
        raise ProfileError(LEVEL_ERROR) from exc


def _skill_named(session: Session, graph: SkillGraph, name: str) -> gap.SkillKey:
    """A name from the skill graph means that skill; any other is a custom skill."""
    if graph_skill := graph.find_by_name(name):
        return graph_skill.id
    if not name.strip():
        raise ProfileError("Enter the name of the skill to add.")
    custom_skill = custom_skill_named(session, graph, name)
    assert custom_skill.id is not None  # stored by custom_skill_named
    return gap.CustomSkillRef(custom_skill.id)


def _posted_skill(skill_id: str, custom_skill_id: str) -> gap.SkillKey | None:
    """The posted graph skill id or custom skill id; None when neither is an ASCII number."""
    if _is_id(skill_id):
        return int(skill_id)
    if _is_id(custom_skill_id):
        return gap.CustomSkillRef(int(custom_skill_id))
    return None


def _is_id(raw: str) -> bool:
    return raw.isascii() and raw.isdecimal()


@router.post("/exclusions", response_class=HTMLResponse)
async def exclude_skill(
    request: Request,
    session: DbSession,
    graph: Graph,
    developer: CurrentDeveloper,
    today: Today,
    roadmap_id: int,
    skill_id: Annotated[str, Form()] = "",
    custom_skill_id: Annotated[str, Form()] = "",
) -> HTMLResponse:
    """Exclude a gap item: a graph skill by `skill_id`, or a custom skill by its id."""
    roadmap = owned_roadmap(session, developer, roadmap_id)
    assert roadmap.id is not None  # a stored roadmap
    skill = _posted_skill(skill_id, custom_skill_id)
    in_gap = {item.skill for item in roadmap_gap(session, graph, developer, roadmap).items}
    if skill is None or skill not in in_gap:
        error = "That skill is not in this gap."
        return render_gap_view(request, session, graph, developer, roadmap, today, error=error)
    session.add(GapAdjustment.storing(roadmap.id, gap.GapAdjustment.exclude(skill)))
    session.commit()
    return render_gap_view(request, session, graph, developer, roadmap, today)


@router.post("/additions", response_class=HTMLResponse)
async def add_skill(
    request: Request,
    session: DbSession,
    graph: Graph,
    developer: CurrentDeveloper,
    today: Today,
    roadmap_id: int,
    name: Annotated[str, Form()] = "",
    level: Annotated[str, Form()] = "",
) -> HTMLResponse:
    """Add a graph skill (its parents follow) or a custom skill to the gap, at a level."""
    roadmap = owned_roadmap(session, developer, roadmap_id)
    assert roadmap.id is not None  # a stored roadmap
    try:
        adjustment = gap.GapAdjustment.add(_skill_named(session, graph, name), _target_level(level))
    except ProfileError as exc:
        return render_gap_view(request, session, graph, developer, roadmap, today, error=str(exc))
    session.add(GapAdjustment.storing(roadmap.id, adjustment))
    session.commit()
    return render_gap_view(request, session, graph, developer, roadmap, today)


@router.delete("/adjustments/{adjustment_id}", response_class=HTMLResponse)
async def undo_adjustment(
    request: Request,
    session: DbSession,
    graph: Graph,
    developer: CurrentDeveloper,
    today: Today,
    roadmap_id: int,
    adjustment_id: int,
) -> HTMLResponse:
    roadmap = owned_roadmap(session, developer, roadmap_id)
    adjustment = session.get(GapAdjustment, adjustment_id)
    if adjustment is None or adjustment.roadmap_id != roadmap.id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "No such gap adjustment.")
    session.delete(adjustment)
    session.commit()
    return render_gap_view(request, session, graph, developer, roadmap, today)
