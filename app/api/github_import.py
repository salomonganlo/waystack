"""Import from GitHub: detected skills from a public username, confirmed one by one.

Nothing read from GitHub is stored: the detected skills live only in the page, and a
confirmed one is posted back like a manual entry, with source "github".
"""

from collections.abc import Sequence, Set
from dataclasses import dataclass
from datetime import date
from typing import Annotated

from fastapi import APIRouter, Form, Request, status
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from sqlmodel import Session

from app.api.profile import (
    ProfileError,
    SkillRating,
    checked_custom_name,
    custom_skill_named,
    graph_skill_id,
    parse_rating,
    profile_rows,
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
from app.models import Developer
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


MISMATCHED_ENTRIES = "The detected skills could not be read: reload the list and try again."


def _refused(request: Request, roadmaps: Roadmaps, today: date, message: str) -> HTMLResponse:
    refused = render_skill_list(request, roadmaps, today, message, out_of_band=True)
    refused.headers["HX-Reswap"] = "none"
    return refused


def _confirm_keys(
    request: Request,
    roadmaps: Roadmaps,
    today: date,
    ratings: Sequence[tuple[str, str, str]],
    template: str,
    models: ChatModels | None = None,
) -> Response:
    """Check every (key, level, years), then store them all, re-plan the active roadmap
    once, and render `template`; a plain form post (no JS, `models` given) is redirected
    to the skill list instead.

    A refusal names the offending skill, shows in the skill list, and stores nothing.
    """
    plain_post = models is not None and not is_htmx(request)
    try:
        if not ratings:
            raise ProfileError("Select at least one skill.")
        checked = [_checked(roadmaps.graph, *entry) for entry in ratings]
    except ProfileError as exc:
        if plain_post:
            return render_profile(
                request,
                roadmaps,
                models,
                today,
                status.HTTP_422_UNPROCESSABLE_CONTENT,
                skill_error=str(exc),
            )
        return _refused(request, roadmaps, today, str(exc))
    for confirmation in checked:
        _store(roadmaps.session, roadmaps.graph, roadmaps.developer, confirmation)
    roadmaps.replan_active()
    if plain_post:
        return RedirectResponse("/profile#skill-list", status.HTTP_303_SEE_OTHER)
    return templates.TemplateResponse(
        request,
        template,
        {
            "rows": profile_rows(roadmaps.session, roadmaps.graph, roadmaps.developer),
            "levels": list(Level),
            "count": len(checked),
            **site_header(roadmaps, today, NavItem.PROFILE),
            "header_oob": True,
        },
    )


@router.post("/confirm", response_class=HTMLResponse)
def confirm_detected_skill(
    request: Request,
    roadmaps: CurrentRoadmaps,
    today: Today,
    skill_id: Annotated[str, Form()] = "",
    custom_name: Annotated[str, Form()] = "",
    level: Annotated[str, Form()] = "",
    years: Annotated[str, Form()] = "",
) -> HTMLResponse:
    """Add (or update) a confirmed detected skill with source "github".

    The detected entry becomes an "added" note and the skill list is swapped out of band.
    A refusal leaves the entry in place and shows the message in the skill list.
    """
    key = f"id:{skill_id}" if skill_id else f"custom:{custom_name}"
    return _confirm_keys(
        request,
        roadmaps,
        today,
        [(key, level, years)],
        "partials/detected_confirmed.html",
    )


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
) -> HTMLResponse:
    """Confirm the `selected` detected skills at once: one re-plan, so one path version.

    `key`, `level` and `years` list every detected entry in the same order.
    """
    keys, levels, all_years = key or [], level or [], years or []
    if not len(keys) == len(levels) == len(all_years):
        return _refused(request, roadmaps, today, MISMATCHED_ENTRIES)
    chosen = set(selected or ())
    ratings = [entry for entry in zip(keys, levels, all_years, strict=True) if entry[0] in chosen]
    return _confirm_keys(
        request, roadmaps, today, ratings, "partials/detected_bulk_confirmed.html", models
    )
