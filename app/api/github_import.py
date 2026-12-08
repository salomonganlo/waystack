"""Import from GitHub: detected skills from a public username, added in one click.

Nothing read from GitHub is stored: the detected skills live only in the page, and a
ticked one is posted back like a manual entry, with source "github".
"""

from collections.abc import Sequence, Set
from dataclasses import dataclass
from datetime import date
from typing import Annotated

from fastapi import APIRouter, Form, Request, status
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from sqlmodel import Session, select

from app.api.profile import (
    ProfileError,
    SkillRating,
    checked_custom_name,
    custom_skill_named,
    graph_skill_id,
    parse_rating,
    profile_rows,
    profile_skill_of,
    render_profile,
    render_skill_list,
    upsert_profile_skill,
)
from app.domain.github_import import DetectedSkill, detect_skills, is_github_username
from app.domain.profile import Level, SkillSource
from app.domain.skill_graph import SkillGraph, skill_name_key
from app.github import GitHubError, GitHubScan
from app.htmx import is_htmx
from app.llm.factory import ChatModels
from app.models import CustomSkill, Developer, ProfileSkill
from app.roadmaps import Roadmaps
from app.site_header import NavItem, site_header
from app.web import (
    ConfiguredModels,
    CurrentDeveloper,
    CurrentRoadmaps,
    DbSession,
    GitHub,
    Graph,
    Today,
    release_connection,
    templates,
)

router = APIRouter(prefix="/profile/github-import")

INVALID_USERNAME = (
    "Enter a valid GitHub username: up to 39 letters, digits or single hyphens,"
    " not starting or ending with a hyphen."
)


def _render_detected(
    request: Request,
    *,
    detected: Sequence[DetectedSkill] = (),
    complete: bool = True,
    owned_skill_ids: Set[int | None] = frozenset(),
    owned_custom_names: Set[str] = frozenset(),
    error: str | None = None,
    status_code: int = status.HTTP_200_OK,
) -> HTMLResponse:
    return templates.TemplateResponse(
        request,
        "partials/detected_skills.html",
        {
            "detected": detected,
            "complete": complete,
            "owned_skill_ids": owned_skill_ids,
            "owned_custom_names": owned_custom_names,
            "error": error,
            "levels": list(Level),
        },
        status_code=status_code,
    )


@router.post("", response_class=HTMLResponse)
async def import_from_github(
    request: Request,
    graph: Graph,
    session: DbSession,
    github: GitHub,
    developer: CurrentDeveloper,
    username: Annotated[str, Form()] = "",
) -> HTMLResponse:
    username = username.strip()
    if not is_github_username(username):
        return _render_detected(
            request, error=INVALID_USERNAME, status_code=status.HTTP_422_UNPROCESSABLE_CONTENT
        )
    await run_in_threadpool(release_connection, session)  # read by the dependencies
    try:
        scan = await github.scan(username)
    except GitHubError as exc:
        return _render_detected(request, error=str(exc))  # 200: manual entry goes on
    return await run_in_threadpool(_render_scan, request, session, graph, developer, scan)


def _render_scan(
    request: Request, session: Session, graph: SkillGraph, developer: Developer, scan: GitHubScan
) -> HTMLResponse:
    """The detected skills of `scan`, marking those already in the profile."""
    rows = profile_rows(session, graph, developer)
    owned_custom_keys = {skill_name_key(row.label) for row in rows if row.is_custom}
    detected = detect_skills(scan.repos, graph)
    return _render_detected(
        request,
        detected=detected,
        complete=scan.complete,
        owned_skill_ids={row.skill_id for row in rows if not row.is_custom},
        owned_custom_names={
            skill.name for skill in detected if skill_name_key(skill.name) in owned_custom_keys
        },
    )


@dataclass(frozen=True, slots=True)
class _Confirmation:
    """A detected skill checked and ready to store: nothing is written until all are."""

    rating: SkillRating
    skill_id: int | None = None
    custom_name: str = ""


def _checked(graph: SkillGraph, key: str, level: str, years: str) -> _Confirmation:
    """Validate one detected skill, named by its `key` ("id:<n>" or "custom:<name>")."""
    kind, _, value = key.partition(":")
    try:
        rating = parse_rating(level, years)
        if kind == "id":
            return _Confirmation(rating, skill_id=graph_skill_id(graph, value))
        return _Confirmation(rating, custom_name=checked_custom_name(graph, value))
    except ProfileError as exc:
        if kind == "id" and value.isdecimal() and int(value) in graph:
            label = graph[int(value)].name
        else:
            label = value or "A skill"
        raise ProfileError(f"{label}: {exc}") from exc


def _existing(
    session: Session, developer: Developer, confirmation: _Confirmation
) -> ProfileSkill | None:
    """The profile row of the confirmed skill, when the developer already has it."""
    if confirmation.skill_id is not None:
        return profile_skill_of(session, developer, skill_id=confirmation.skill_id)
    custom = session.exec(
        select(CustomSkill).where(CustomSkill.name_key == skill_name_key(confirmation.custom_name))
    ).first()
    if custom is None:
        return None
    return profile_skill_of(session, developer, custom_skill_id=custom.id)


def _store(
    session: Session, graph: SkillGraph, developer: Developer, confirmation: _Confirmation
) -> None:
    if confirmation.skill_id is not None:
        upsert_profile_skill(
            session,
            developer,
            confirmation.rating,
            skill_id=confirmation.skill_id,
            source=SkillSource.GITHUB,
        )
    else:
        upsert_profile_skill(
            session,
            developer,
            confirmation.rating,
            custom_skill_id=custom_skill_named(session, graph, confirmation.custom_name).id,
            source=SkillSource.GITHUB,
        )


NOTHING_SELECTED = "Select at least one skill that is not in your profile yet."
MISMATCHED_ENTRIES = "The detected skills could not be read: reload the list and try again."


def _refused(
    request: Request, roadmaps: Roadmaps, models: ChatModels, today: date, message: str
) -> HTMLResponse:
    """`message` in the skill list: swapped out of band, the detected list left editable;
    for a plain form post (no JS), the whole profile page."""
    if not is_htmx(request):
        return render_profile(
            request,
            roadmaps,
            models,
            today,
            status.HTTP_422_UNPROCESSABLE_CONTENT,
            skill_error=message,
        )
    refused = render_skill_list(request, roadmaps, today, message, out_of_band=True)
    refused.headers["HX-Reswap"] = "none"
    return refused


@router.post("/confirm-selected", response_model=None)
def confirm_selected_skills(
    request: Request,
    roadmaps: CurrentRoadmaps,
    models: ConfiguredModels,
    today: Today,
    key: Annotated[list[str] | None, Form()] = None,
    level: Annotated[list[str] | None, Form()] = None,
    years: Annotated[list[str] | None, Form()] = None,
    selected: Annotated[list[str] | None, Form()] = None,
) -> Response:
    """Add the `selected` detected skills (source "github") at once: every one is checked
    before any is stored, then the active roadmap is re-planned once, so one path version.

    `key`, `level` and `years` list every detected entry in the same order. HTMX replaces
    the detected list with a count and swaps the skill list out of band; a plain form post
    (no JS) is redirected to the skill list. A refusal names the offending skill, shows in
    the skill list, and stores nothing.
    """
    keys, levels, all_years = key or [], level or [], years or []
    if not len(keys) == len(levels) == len(all_years):
        return _refused(request, roadmaps, models, today, MISMATCHED_ENTRIES)
    chosen = set(selected or ())
    ratings = [entry for entry in zip(keys, levels, all_years, strict=True) if entry[0] in chosen]
    try:
        checked = [_checked(roadmaps.graph, *entry) for entry in ratings]
        new = [
            confirmation
            for confirmation in checked
            if not _existing(roadmaps.session, roadmaps.developer, confirmation)
        ]
        if not new:
            raise ProfileError(NOTHING_SELECTED)
    except ProfileError as exc:
        return _refused(request, roadmaps, models, today, str(exc))
    for confirmation in new:
        _store(roadmaps.session, roadmaps.graph, roadmaps.developer, confirmation)
    roadmaps.replan_active()
    if not is_htmx(request):
        return RedirectResponse("/profile#skill-list", status.HTTP_303_SEE_OTHER)
    return templates.TemplateResponse(
        request,
        "partials/detected_bulk_confirmed.html",
        {
            "rows": profile_rows(roadmaps.session, roadmaps.graph, roadmaps.developer),
            "levels": list(Level),
            "count": len(new),
            **site_header(roadmaps, today, NavItem.PROFILE),
            "header_oob": True,
        },
    )
