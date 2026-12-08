"""The skill map page (#190): the skill graph coloured by where the developer stands,
against their skill profile and the active roadmap's latest path version."""

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse

from app.domain.skill_map import skill_map
from app.site_header import NavItem, site_header
from app.web import CurrentRoadmaps, Today, templates

router = APIRouter(prefix="/skill-map")


@router.get("", response_class=HTMLResponse)
def show_skill_map(request: Request, roadmaps: CurrentRoadmaps, today: Today) -> HTMLResponse:
    roadmap = roadmaps.active()
    latest = roadmaps.latest_version(roadmap) if roadmap else None
    found = skill_map(roadmaps.graph, roadmaps.profile_levels(), latest.steps if latest else [])
    return templates.TemplateResponse(
        request,
        "skill_map.html",
        {
            "map": found,
            "roadmap": roadmap,
            "custom_label": roadmaps.labeller(skill for skill, _ in found.custom),
            **site_header(roadmaps, today, NavItem.SKILL_MAP),
        },
    )
