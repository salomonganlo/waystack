"""The developer's skill profile: graph skills and custom skills, each with level and years.

Mutating routes answer HTMX with the re-rendered skill list partial; a refused
change re-renders it with a message and status 422.
"""

from datetime import date
from enum import StrEnum
from typing import Annotated

from fastapi import APIRouter, Form, HTTPException, Query, Request, status
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlmodel import Session, col, select

from app.api.roadmaps import goal_panel
from app.domain.profile import Level
from app.domain.runway import parse_runway
from app.domain.skill_graph import SkillGraph, skill_name_key
from app.htmx import is_htmx
from app.llm.factory import ChatModels
from app.models import CustomSkill, Developer, DomainExperience, ProfileSkill
from app.roadmap_page import developer_runway
from app.roadmaps import Roadmaps
from app.site_header import NavItem, site_header
from app.skill_profile import (
    ProfileError,
    checked_custom_name,
    find_profile_skill,
    graph_skill_id,
    parse_rating,
    profile_rows,
    rate_skill,
    remove_skill,
    skill_options,
    upsert_profile_skill,
)
from app.skill_profile import rated_profile as rated_profile  # still imported from here
from app.web import (
    ConfiguredModels,
    CurrentDeveloper,
    CurrentRoadmaps,
    Graph,
    RowId,
    Today,
    templates,
)

router = APIRouter(prefix="/profile")


def domain_rows(session: Session, developer: Developer) -> list[DomainExperience]:
    """The developer's domain experience, by domain."""
    rows = session.exec(
        select(DomainExperience).where(DomainExperience.developer_id == developer.id)
    ).all()
    return sorted(rows, key=lambda row: row.domain_key)


def render_skill_list(
    request: Request,
    roadmaps: Roadmaps,
    today: date,
    error: str | None = None,
    *,
    out_of_band: bool = False,
) -> HTMLResponse:
    return templates.TemplateResponse(
        request,
        "partials/skill_list.html",
        {
            "rows": profile_rows(roadmaps.session, roadmaps.graph, roadmaps.developer),
            "levels": list(Level),
            "error": error,
            "out_of_band": out_of_band,
            **site_header(roadmaps, today, NavItem.PROFILE),
            "header_oob": True,
        },
        status_code=status.HTTP_422_UNPROCESSABLE_CONTENT if error else status.HTTP_200_OK,
    )


def custom_skill_named(session: Session, graph: SkillGraph, name: str) -> CustomSkill:
    """The custom skill with this name's `skill_name_key`, created if new.

    Graph skill names are refused.
    """
    name = checked_custom_name(graph, name)
    key = skill_name_key(name)
    # ON CONFLICT DO NOTHING: when another request stored the key first, theirs is reused.
    session.exec(
        sqlite_insert(CustomSkill)
        .values(name=name, name_key=key)
        .on_conflict_do_nothing(index_elements=[col(CustomSkill.name_key)])
    )
    return session.exec(select(CustomSkill).where(CustomSkill.name_key == key)).one()


def _no_such_skill() -> HTTPException:
    return HTTPException(status.HTTP_404_NOT_FOUND, "No such skill in your profile.")


def _owned_profile_skill(session: Session, developer: Developer, row_id: int) -> ProfileSkill:
    """A row of this developer's profile; any other id is "not found", even if it exists."""
    profile_skill = find_profile_skill(session, developer, row_id)
    if profile_skill is None:
        raise _no_such_skill()
    return profile_skill


class SettingsCard(StrEnum):
    """A settings card of the profile page, folded away until opened (#191)."""

    DOMAINS = "domains"
    RUNWAY = "runway"
    MODEL = "model"


UNKNOWN_MODEL = "That model is not configured: choose one from the list."


def render_model_picker(
    request: Request, roadmaps: Roadmaps, models: ChatModels, error: str | None = None
) -> HTMLResponse:
    """The preferred-model picker: the configured models only, `Default order` first."""
    return templates.TemplateResponse(
        request,
        "partials/model_picker.html",
        {
            "developer": roadmaps.developer,
            "model_choices": models.distinct_choices,
            "model_error": error,
            "open_card": SettingsCard.MODEL,
        },
        status_code=status.HTTP_422_UNPROCESSABLE_CONTENT if error else status.HTTP_200_OK,
    )


@router.post("/preferred-model", response_model=None)
def set_preferred_model(
    request: Request,
    roadmaps: CurrentRoadmaps,
    models: ConfiguredModels,
    today: Today,
    preferred_model: Annotated[str, Form()] = "",
) -> Response:
    """Store the developer's preferred model (empty: the default order), one of the
    configured models only. HTMX swaps the picker; a plain form post (no JS) is redirected
    back to it, or gets the whole page with the error."""
    htmx = is_htmx(request)
    if preferred_model and preferred_model not in (choice.name for choice in models.choices):
        if htmx:
            return render_model_picker(request, roadmaps, models, UNKNOWN_MODEL)
        return render_profile(
            request, roadmaps, models, today, status.HTTP_422_UNPROCESSABLE_CONTENT, UNKNOWN_MODEL
        )
    developer = roadmaps.developer
    developer.preferred_model = preferred_model or None
    roadmaps.session.add(developer)
    roadmaps.session.commit()
    if htmx:
        return render_model_picker(request, roadmaps, models)
    return RedirectResponse("/profile?open=model#model-picker", status.HTTP_303_SEE_OTHER)


def render_runway(
    request: Request,
    roadmaps: Roadmaps,
    today: date,
    error: str | None = None,
    duration: str = "",
) -> HTMLResponse:
    """The runway form with its current value; a refused `duration` shows `error` with 422
    and stays in the field to fix. The header is swapped out of band, as its deadline chip
    follows the runway."""
    return templates.TemplateResponse(
        request,
        "partials/runway.html",
        {
            "developer": roadmaps.developer,
            "runway": developer_runway(roadmaps.developer, today),
            "runway_error": error,
            "runway_duration": duration,
            "open_card": SettingsCard.RUNWAY,
            **site_header(roadmaps, today, NavItem.PROFILE),
            "header_oob": True,
        },
        status_code=status.HTTP_422_UNPROCESSABLE_CONTENT if error else status.HTTP_200_OK,
    )


@router.post("/runway", response_model=None)
def set_runway(
    request: Request,
    roadmaps: CurrentRoadmaps,
    models: ConfiguredModels,
    today: Today,
    duration: Annotated[str, Form()] = "",
) -> Response:
    """Store the runway as the date `duration` from today. HTMX swaps the runway form; a
    plain form post is redirected back to it, or gets the whole page with the error."""
    htmx = is_htmx(request)
    try:
        runway_end = parse_runway(duration, today)
    except ValueError as exc:
        if htmx:
            return render_runway(request, roadmaps, today, str(exc), duration)
        return render_profile(
            request,
            roadmaps,
            models,
            today,
            status.HTTP_422_UNPROCESSABLE_CONTENT,
            runway_error=str(exc),
            runway_duration=duration,
        )
    roadmaps.set_runway(runway_end, today)
    if htmx:
        return render_runway(request, roadmaps, today)
    return RedirectResponse("/profile?open=runway#runway", status.HTTP_303_SEE_OTHER)


@router.post("/runway/confirm", response_model=None)
def confirm_runway(request: Request, roadmaps: CurrentRoadmaps, today: Today) -> Response:
    """Start the same runway duration again from today: an old runway still holds."""
    roadmaps.confirm_runway(today)
    if is_htmx(request):
        return render_runway(request, roadmaps, today)
    return RedirectResponse("/profile?open=runway#runway", status.HTTP_303_SEE_OTHER)


@router.post("/runway/clear", response_model=None)
def clear_runway(request: Request, roadmaps: CurrentRoadmaps, today: Today) -> Response:
    """Delete the runway: roadmaps go back to their optional target date."""
    roadmaps.set_runway(None, today)
    if is_htmx(request):
        return render_runway(request, roadmaps, today)
    return RedirectResponse("/profile?open=runway#runway", status.HTTP_303_SEE_OTHER)


def render_profile(
    request: Request,
    roadmaps: Roadmaps,
    models: ChatModels,
    today: date,
    status_code: int = status.HTTP_200_OK,
    error: str | None = None,
    runway_error: str | None = None,
    runway_duration: str = "",
    domain_error: str | None = None,
    open_card: SettingsCard | None = None,
    skill_error: str | None = None,
) -> HTMLResponse:
    """The whole skill profile page; `error` shows in the model picker, `runway_error` in
    the runway form (keeping the refused `runway_duration`), `domain_error` in the domain
    experience form, each opening its settings card; `open_card` (domains, runway or model)
    opens that one too; `skill_error` shows in the skill list."""
    return templates.TemplateResponse(
        request,
        "profile.html",
        {
            "developer": roadmaps.developer,
            "model_choices": models.distinct_choices,
            "model_error": error,
            "runway": developer_runway(roadmaps.developer, today),
            "runway_error": runway_error,
            "runway_duration": runway_duration,
            "rows": profile_rows(roadmaps.session, roadmaps.graph, roadmaps.developer),
            "levels": list(Level),
            "options": skill_options(roadmaps.graph),
            "domain_rows": domain_rows(roadmaps.session, roadmaps.developer),
            "domain_error": domain_error,
            "open_card": open_card,
            "skill_error": skill_error,
            **goal_panel(request, roadmaps),
            **site_header(roadmaps, today, NavItem.PROFILE),
        },
        status_code=status_code,
    )


@router.get("", response_class=HTMLResponse)
def skill_profile(
    request: Request,
    roadmaps: CurrentRoadmaps,
    models: ConfiguredModels,
    today: Today,
    open_card: Annotated[SettingsCard | None, Query(alias="open")] = None,
) -> HTMLResponse:
    """The skill profile page; `?open=` names a settings card to show open: a plain
    form post that saved it comes back here."""
    return render_profile(request, roadmaps, models, today, open_card=open_card)


@router.get("/skill-options", response_class=HTMLResponse)
def search_skill_options(
    request: Request, graph: Graph, _developer: CurrentDeveloper, q: str = ""
) -> HTMLResponse:
    return templates.TemplateResponse(
        request, "partials/skill_options.html", {"options": skill_options(graph, q)}
    )


@router.post("/skills", response_class=HTMLResponse)
def add_graph_skill(
    request: Request,
    roadmaps: CurrentRoadmaps,
    today: Today,
    skill_id: Annotated[str, Form()] = "",
    level: Annotated[str, Form()] = "",
    years: Annotated[str, Form()] = "",
) -> HTMLResponse:
    try:
        rating = parse_rating(level, years)
        upsert_profile_skill(
            roadmaps.session,
            roadmaps.developer,
            rating,
            skill_id=graph_skill_id(roadmaps.graph, skill_id),
        )
    except ProfileError as exc:
        return render_skill_list(request, roadmaps, today, str(exc))
    roadmaps.replan_active()
    return render_skill_list(request, roadmaps, today)


@router.post("/custom-skills", response_class=HTMLResponse)
def add_custom_skill(
    request: Request,
    roadmaps: CurrentRoadmaps,
    today: Today,
    name: Annotated[str, Form()] = "",
    level: Annotated[str, Form()] = "",
    years: Annotated[str, Form()] = "",
) -> HTMLResponse:
    try:
        rating = parse_rating(level, years)
        custom_skill = custom_skill_named(roadmaps.session, roadmaps.graph, name)
        upsert_profile_skill(
            roadmaps.session, roadmaps.developer, rating, custom_skill_id=custom_skill.id
        )
    except ProfileError as exc:
        return render_skill_list(request, roadmaps, today, str(exc))
    roadmaps.replan_active()
    return render_skill_list(request, roadmaps, today)


@router.put("/skills/{row_id}", response_class=HTMLResponse)
def edit_skill(
    request: Request,
    roadmaps: CurrentRoadmaps,
    today: Today,
    row_id: RowId,
    level: Annotated[str, Form()] = "",
    years: Annotated[str, Form()] = "",
) -> HTMLResponse:
    profile_skill = _owned_profile_skill(roadmaps.session, roadmaps.developer, row_id)
    try:
        rating = parse_rating(level, years)
    except ProfileError as exc:
        return render_skill_list(request, roadmaps, today, str(exc))
    if not rate_skill(roadmaps, profile_skill, rating):
        raise _no_such_skill()
    return render_skill_list(request, roadmaps, today)


@router.delete("/skills/{row_id}", response_class=HTMLResponse)
def delete_skill(
    request: Request, roadmaps: CurrentRoadmaps, today: Today, row_id: RowId
) -> HTMLResponse:
    remove_skill(roadmaps, _owned_profile_skill(roadmaps.session, roadmaps.developer, row_id))
    return render_skill_list(request, roadmaps, today)
