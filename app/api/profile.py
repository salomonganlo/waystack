"""The developer's skill profile: graph skills and custom skills, each with level and years.

Mutating routes answer HTMX with the re-rendered skill list partial; a refused
change re-renders it with a message and status 422.
"""

from dataclasses import dataclass
from datetime import date
from enum import StrEnum
from typing import Annotated

from fastapi import APIRouter, Form, HTTPException, Query, Request, status
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from pydantic import BaseModel, Field, TypeAdapter, ValidationError
from sqlmodel import Session, select

from app.api.roadmaps import goal_panel
from app.db import insert_into
from app.domain.profile import (
    MAX_CUSTOM_NAME,
    MAX_YEARS,
    YEARS_ERROR,
    Level,
    RatedSkill,
    SkillSource,
    years_input,
)
from app.domain.runway import parse_runway
from app.domain.skill_graph import SkillGraph, skill_name_key
from app.htmx import is_htmx
from app.llm.factory import ChatModels
from app.models import CustomSkill, Developer, DomainExperience, ProfileSkill
from app.roadmap_page import developer_runway
from app.roadmaps import Roadmaps
from app.site_header import NavItem, site_header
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


class SkillRating(BaseModel):
    level: Level
    years: Annotated[int, Field(strict=True, ge=0, le=MAX_YEARS)]


RATING_ERRORS = {
    "level": "Choose a level: Beginner, Intermediate, Advanced or Expert.",
    "years": YEARS_ERROR,
}


class ProfileError(Exception):
    """A change to the skill profile that is refused, with the message to show."""


@dataclass(frozen=True, slots=True)
class ProfileRow:
    id: int
    label: str
    level: Level
    years: int
    source: SkillSource
    skill_id: int | None
    is_custom: bool


@dataclass(frozen=True, slots=True)
class SkillOption:
    id: int
    label: str


def _skill_options(graph: SkillGraph, query: str = "") -> list[SkillOption]:
    needle = query.strip().casefold()
    options = (SkillOption(skill.id, graph.path_label(skill.id)) for skill in graph)
    return sorted(
        (option for option in options if needle in option.label.casefold()),
        key=lambda option: option.label.casefold(),
    )


def profile_rows(session: Session, graph: SkillGraph, developer: Developer) -> list[ProfileRow]:
    profile_skills = session.exec(
        select(ProfileSkill).where(ProfileSkill.developer_id == developer.id)
    ).all()
    rows = [
        ProfileRow(
            id=profile_skill.id or 0,
            label=(
                profile_skill.custom_skill.name
                if profile_skill.custom_skill
                else graph.path_label(profile_skill.skill_id or 0)
            ),
            level=profile_skill.level,
            years=profile_skill.years,
            source=profile_skill.source,
            skill_id=profile_skill.skill_id,
            is_custom=profile_skill.custom_skill is not None,
        )
        for profile_skill in profile_skills
    ]
    return sorted(rows, key=lambda row: row.label.casefold())


def rated_profile(roadmaps: Roadmaps) -> tuple[RatedSkill, ...]:
    """The developer's skill profile as the prompts read it, by name."""
    return tuple(
        RatedSkill(row.label, row.level, row.years)
        for row in profile_rows(roadmaps.session, roadmaps.graph, roadmaps.developer)
    )


def domain_rows(session: Session, developer: Developer) -> list[DomainExperience]:
    """The developer's domain experience, by domain."""
    rows = session.exec(
        select(DomainExperience).where(DomainExperience.developer_id == developer.id)
    ).all()
    return sorted(rows, key=lambda row: row.domain_key)


def parse_rating(level: str, years: str) -> SkillRating:
    # A strict int refuses text, so only plain digits are converted (see `years_input`).
    try:
        return SkillRating.model_validate({"level": level, "years": years_input(years)})
    except ValidationError as exc:
        raise ProfileError(RATING_ERRORS[str(exc.errors()[0]["loc"][0])]) from exc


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


# Pydantic int: refuses non-ASCII digits that int() would read (int("٣") == 3).
SKILL_ID = TypeAdapter(int)
NOT_IN_GRAPH = "That skill is not in the skill graph: add it as a custom skill."


def graph_skill_id(graph: SkillGraph, raw_id: str) -> int:
    """The posted id of a skill in the graph; anything else, malformed or unknown, is refused."""
    try:
        skill_id = SKILL_ID.validate_python(raw_id)
    except ValidationError as exc:
        raise ProfileError(NOT_IN_GRAPH) from exc
    if skill_id not in graph:
        raise ProfileError(NOT_IN_GRAPH)
    return skill_id


def checked_custom_name(graph: SkillGraph, name: str) -> str:
    """The custom skill name with its whitespace collapsed; a blank, too long or graph name
    is refused."""
    name = " ".join(name.split())
    if not name:
        raise ProfileError("Enter the name of the custom skill.")
    if len(name) > MAX_CUSTOM_NAME:
        raise ProfileError(f"A skill name has at most {MAX_CUSTOM_NAME} characters.")
    if graph_skill := graph.find_by_name(name):
        raise ProfileError(
            f"{graph_skill.name} is in the skill graph as {graph.path_label(graph_skill.id)}:"
            " add it from the skill graph instead."
        )
    return name


def custom_skill_named(session: Session, graph: SkillGraph, name: str) -> CustomSkill:
    """The custom skill with this name's `skill_name_key`, created if new.

    Graph skill names are refused.
    """
    name = checked_custom_name(graph, name)
    key = skill_name_key(name)
    # ON CONFLICT DO NOTHING: when another request stored the key first, theirs is reused. It
    # names no index: on Postgres, two inserts at once can clash on the unique name instead.
    # A clash on the id is skipped too, and then no row has the key.
    session.exec(
        insert_into(session, CustomSkill).values(name=name, name_key=key).on_conflict_do_nothing()
    )
    stored = session.exec(select(CustomSkill).where(CustomSkill.name_key == key)).one_or_none()
    if stored is None:
        raise RuntimeError("a custom skill was not stored: is its id sequence behind the table?")
    return stored


def profile_skill_of(
    session: Session,
    developer: Developer,
    *,
    skill_id: int | None = None,
    custom_skill_id: int | None = None,
) -> ProfileSkill | None:
    """The developer's profile row for this graph skill (or custom skill), if any."""
    same_skill = (
        ProfileSkill.skill_id == skill_id
        if skill_id is not None
        else ProfileSkill.custom_skill_id == custom_skill_id
    )
    return session.exec(
        select(ProfileSkill).where(ProfileSkill.developer_id == developer.id, same_skill)
    ).first()


def upsert_profile_skill(
    session: Session,
    developer: Developer,
    rating: SkillRating,
    *,
    skill_id: int | None = None,
    custom_skill_id: int | None = None,
    source: SkillSource = SkillSource.MANUAL,
) -> None:
    """Add a skill to the profile, or update its level and years when the developer already
    has it: `source` is who first added the skill and never changes (#28)."""
    existing = profile_skill_of(
        session, developer, skill_id=skill_id, custom_skill_id=custom_skill_id
    )
    profile_skill = existing or ProfileSkill(
        developer_id=developer.id or 0,
        skill_id=skill_id,
        custom_skill_id=custom_skill_id,
        source=source,
        **rating.model_dump(),
    )
    profile_skill.sqlmodel_update(rating.model_dump())
    session.add(profile_skill)
    session.commit()


def _owned_profile_skill(session: Session, developer: Developer, row_id: int) -> ProfileSkill:
    """A row of this developer's profile; any other id is "not found", even if it exists."""
    profile_skill = session.get(ProfileSkill, row_id)
    if profile_skill is None or profile_skill.developer_id != developer.id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "No such skill in your profile.")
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
            "options": _skill_options(roadmaps.graph),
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
def skill_options(
    request: Request, graph: Graph, _developer: CurrentDeveloper, q: str = ""
) -> HTMLResponse:
    return templates.TemplateResponse(
        request, "partials/skill_options.html", {"options": _skill_options(graph, q)}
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
    session = roadmaps.session
    profile_skill = _owned_profile_skill(session, roadmaps.developer, row_id)
    try:
        rating = parse_rating(level, years)
    except ProfileError as exc:
        return render_skill_list(request, roadmaps, today, str(exc))
    profile_skill.sqlmodel_update(rating.model_dump())
    session.add(profile_skill)
    session.commit()
    roadmaps.replan_active()
    return render_skill_list(request, roadmaps, today)


@router.delete("/skills/{row_id}", response_class=HTMLResponse)
def remove_skill(
    request: Request, roadmaps: CurrentRoadmaps, today: Today, row_id: RowId
) -> HTMLResponse:
    session = roadmaps.session
    session.delete(_owned_profile_skill(session, roadmaps.developer, row_id))
    session.commit()
    roadmaps.replan_active()
    return render_skill_list(request, roadmaps, today)
