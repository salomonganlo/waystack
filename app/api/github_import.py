"""Import from GitHub: detected skills from a public username, confirmed one by one.

Nothing read from GitHub is stored: the detected skills live only in the page, and a
confirmed one is posted back like a manual entry, with source "github".
"""

from collections.abc import Sequence, Set
from typing import Annotated

from fastapi import APIRouter, Form, Request, status
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import HTMLResponse
from sqlmodel import Session

from app.api.profile import (
    ProfileError,
    custom_skill_named,
    graph_skill_id,
    parse_rating,
    profile_rows,
    render_skill_list,
    upsert_profile_skill,
)
from app.api.roadmaps import active_header, replan_active_roadmap
from app.domain.github_import import DetectedSkill, detect_skills, is_github_username
from app.domain.profile import Level, SkillSource
from app.domain.skill_graph import SkillGraph, skill_name_key
from app.github import GitHubError, GitHubScan
from app.models import Developer
from app.web import CurrentDeveloper, DbSession, GitHub, Graph, release_connection, templates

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


def _store_detected(
    session: Session, graph: SkillGraph, developer: Developer, key: str, level: str, years: str
) -> None:
    """Add (or update) one detected skill, named by its `key` ("id:<n>" or "custom:<name>")."""
    rating = parse_rating(level, years)
    kind, _, value = key.partition(":")
    if kind == "id":
        upsert_profile_skill(
            session,
            developer,
            rating,
            skill_id=graph_skill_id(graph, value),
            source=SkillSource.GITHUB,
        )
    else:
        upsert_profile_skill(
            session,
            developer,
            rating,
            custom_skill_id=custom_skill_named(session, graph, value).id,
            source=SkillSource.GITHUB,
        )


def _confirm_keys(
    request: Request,
    session: Session,
    graph: SkillGraph,
    developer: Developer,
    ratings: Sequence[tuple[str, str, str]],
    template: str,
) -> HTMLResponse:
    """Store each (key, level, years), re-plan the active roadmap once, and render `template`.

    A refusal stops the batch and shows the message in the skill list; the entries stay.
    """
    try:
        for key, level, years in ratings:
            _store_detected(session, graph, developer, key, level, years)
    except ProfileError as exc:
        refused = render_skill_list(request, session, graph, developer, str(exc), out_of_band=True)
        refused.headers["HX-Reswap"] = "none"
        return refused
    replan_active_roadmap(session, graph, developer)
    return templates.TemplateResponse(
        request,
        template,
        {
            "rows": profile_rows(session, graph, developer),
            "levels": list(Level),
            "count": len(ratings),
            **active_header(session, graph, developer),
            "header_oob": True,
        },
    )


@router.post("/confirm", response_class=HTMLResponse)
def confirm_detected_skill(
    request: Request,
    session: DbSession,
    graph: Graph,
    developer: CurrentDeveloper,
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
        session,
        graph,
        developer,
        [(key, level, years)],
        "partials/detected_confirmed.html",
    )


@router.post("/confirm-selected", response_class=HTMLResponse)
def confirm_selected_skills(
    request: Request,
    session: DbSession,
    graph: Graph,
    developer: CurrentDeveloper,
    key: Annotated[list[str] | None, Form()] = None,
    level: Annotated[list[str] | None, Form()] = None,
    years: Annotated[list[str] | None, Form()] = None,
    selected: Annotated[list[str] | None, Form()] = None,
) -> HTMLResponse:
    """Confirm the `selected` detected skills at once: one re-plan, so one path version.

    `key`, `level` and `years` list every detected entry in the same order.
    """
    chosen = set(selected or ())
    ratings = [
        (entry, entry_level, entry_years)
        for entry, entry_level, entry_years in zip(
            key or (), level or (), years or (), strict=False
        )
        if entry in chosen
    ]
    return _confirm_keys(
        request, session, graph, developer, ratings, "partials/detected_bulk_confirmed.html"
    )
