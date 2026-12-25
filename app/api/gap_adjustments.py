"""Gap adjustments: the developer excludes, adds or undoes skills in a roadmap's gap.

Each change is stored as a gap adjustment of the roadmap; every route answers HTMX with
the recomputed gap view. A refused change re-renders it with a message and status 422.
Plain form posts work without JavaScript (#153): a redirect back to the roadmap page, or
the whole page with the message.
"""

from dataclasses import dataclass
from datetime import date
from typing import Annotated

from fastapi import APIRouter, Depends, Form, HTTPException, Request, status
from fastapi.responses import RedirectResponse, Response
from sqlmodel import Session

from app.api.profile import ProfileError, custom_skill_named
from app.api.roadmaps import owned_roadmap, render_gap_view
from app.domain import gap
from app.domain.profile import Level
from app.domain.skill_graph import SkillGraph
from app.htmx import is_htmx
from app.models import GapAdjustment, Roadmap
from app.roadmaps import Roadmaps
from app.web import CurrentRoadmaps, RowId, Today

router = APIRouter(prefix="/roadmaps/{roadmap_id}")

LEVEL_ERROR = "Choose a target level: Beginner, Intermediate, Advanced or Expert."


MANDATORY_ERROR = "AI-assisted coding is always part of the path: it cannot be excluded."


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


@dataclass(frozen=True, slots=True)
class Click:
    """Where on the page a gap change was asked for, so that a refusal shows there."""

    request: Request
    changed_under_gap: bool  # the page showed "What changed" under the gap form
    suggestion: str | None  # the market or product needs suggestion clicked, by its name


def get_click(
    request: Request,
    changed_under_gap: Annotated[bool, Form()] = False,
    from_suggestion: Annotated[bool, Form()] = False,
    name: Annotated[str, Form()] = "",
) -> Click:
    return Click(request, changed_under_gap, name if from_suggestion else None)


GapClick = Annotated[Click, Depends(get_click)]


def _answer(
    click: Click,
    roadmaps: Roadmaps,
    roadmap: Roadmap,
    today: date,
    error: str | None = None,
) -> Response:
    """The recomputed gap view for HTMX; for a plain form post, a redirect back to the
    roadmap page, or the whole page with the `error` (422). For HTMX the error shows where
    the click was; the refusal changed nothing, so "What changed" stays where it was."""
    request = click.request
    if is_htmx(request):
        return render_gap_view(
            request,
            roadmaps,
            roadmap,
            today,
            gap_change=click.changed_under_gap or not error,
            error=error,
            error_at_click=True,
            refused_suggestion=click.suggestion,
        )
    if error:
        return render_gap_view(request, roadmaps, roadmap, today, page=True, error=error)
    return RedirectResponse(f"/roadmaps/{roadmap.id}", status.HTTP_303_SEE_OTHER)


@router.post("/exclusions", response_model=None)
def exclude_skill(
    click: GapClick,
    roadmaps: CurrentRoadmaps,
    today: Today,
    roadmap_id: RowId,
    skill_id: Annotated[str, Form()] = "",
    custom_skill_id: Annotated[str, Form()] = "",
) -> Response:
    """Exclude a gap item: a graph skill by `skill_id`, or a custom skill by its id."""
    roadmap = owned_roadmap(roadmaps, roadmap_id)
    session = roadmaps.session
    assert roadmap.id is not None  # a stored roadmap
    skill = _posted_skill(skill_id, custom_skill_id)
    current = roadmaps.gap(roadmap)
    if any(item.mandatory and item.skill == skill for item in (*current.items, *current.covered)):
        return _answer(click, roadmaps, roadmap, today, MANDATORY_ERROR)
    if skill is None or skill not in {item.skill for item in current.items}:
        return _answer(click, roadmaps, roadmap, today, "That skill is not in this gap.")
    session.add(GapAdjustment.storing(roadmap.id, gap.GapAdjustment.exclude(skill)))
    session.commit()
    return _answer(click, roadmaps, roadmap, today)


@router.post("/additions", response_model=None)
def add_skill(
    click: GapClick,
    roadmaps: CurrentRoadmaps,
    today: Today,
    roadmap_id: RowId,
    name: Annotated[str, Form()] = "",
    level: Annotated[str, Form()] = "",
) -> Response:
    """Add a graph skill (its parents follow) or a custom skill to the gap, at a level;
    refused when the path would grow past its limit."""
    roadmap = owned_roadmap(roadmaps, roadmap_id)
    try:
        adjustment = gap.GapAdjustment.add(
            _skill_named(roadmaps.session, roadmaps.graph, name), _target_level(level)
        )
    except ProfileError as exc:
        return _answer(click, roadmaps, roadmap, today, str(exc))
    refused = roadmaps.add_adjustment(roadmap, adjustment)
    return _answer(click, roadmaps, roadmap, today, refused)


@router.post("/adjustments/{adjustment_id}/delete", response_model=None)
def undo_adjustment(
    click: GapClick,
    roadmaps: CurrentRoadmaps,
    today: Today,
    roadmap_id: RowId,
    adjustment_id: RowId,
) -> Response:
    """Undo one adjustment of the roadmap (a POST, so a plain form can send it)."""
    roadmap = owned_roadmap(roadmaps, roadmap_id)
    adjustment = roadmaps.session.get(GapAdjustment, adjustment_id)
    if adjustment is None or adjustment.roadmap_id != roadmap.id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "No such gap adjustment.")
    refused = roadmaps.undo_adjustment(roadmap, adjustment)
    return _answer(click, roadmaps, roadmap, today, refused)
