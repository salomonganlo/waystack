"""Import from GitHub: detected skills from a public username, added in one click.

Nothing read from GitHub is stored: the detected skills live only in the page, and a
ticked one is posted back like a manual entry, with source "github".
"""

from collections import Counter
from collections.abc import Sequence
from datetime import date
from typing import Annotated

from fastapi import APIRouter, Depends, Form, Request, status
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import HTMLResponse, RedirectResponse, Response

from app.api.profile import render_profile, render_skill_list
from app.domain.github_import import is_github_username
from app.domain.profile import Level
from app.domain.safe_input import whole_number
from app.domain.skill_graph import SkillGraph
from app.github_import import (
    INVALID_USERNAME,
    MAX_CONFIRMED_SKILLS,
    Confirmation,
    DetectedRow,
    ImportScan,
    Outcome,
    TooManyImports,
    confirm_skills,
    detected_rows,
    scan_github,
)
from app.htmx import is_htmx
from app.llm.factory import ChatModels
from app.roadmaps import Roadmaps
from app.site_header import NavItem, site_header
from app.skill_profile import (
    ProfileError,
    checked_custom_name,
    graph_skill_id,
    parse_rating,
    profile_rows,
)
from app.web import (
    MAX_ROW_ID,
    ConfiguredModels,
    CurrentRoadmaps,
    CurrentTime,
    GitHub,
    ImportsPerHour,
    Today,
    templates,
)

router = APIRouter(prefix="/profile/github-import")

CHOICE = "choice:"  # the radio group of a detected skill already in the profile


class DetectedEntry(DetectedRow):
    """A detected skill as the import form lists it."""

    @property
    def key(self) -> str:
        """The form key that names the skill: "id:<n>", or "custom:<name>"."""
        skill = self.skill
        return f"custom:{skill.name}" if skill.skill_id is None else f"id:{skill.skill_id}"

    @property
    def choice(self) -> str:
        """The name of the "Keep mine" / "Use suggested" radio group."""
        return CHOICE + self.key


def _render_detected(
    request: Request,
    *,
    detected: Sequence[DetectedEntry] = (),
    notice: str | None = None,
    error: str | None = None,
    status_code: int = status.HTTP_200_OK,
) -> HTMLResponse:
    return templates.TemplateResponse(
        request,
        "partials/detected_skills.html",
        {"detected": detected, "notice": notice, "error": error, "levels": list(Level)},
        status_code=status_code,
    )


@router.post("", response_class=HTMLResponse)
async def import_from_github(
    request: Request,
    roadmaps: CurrentRoadmaps,
    github: GitHub,
    per_hour: ImportsPerHour,
    now: CurrentTime,
    username: Annotated[str, Form()] = "",
) -> HTMLResponse:
    username = username.strip()
    if not is_github_username(username):
        return _render_detected(
            request, error=INVALID_USERNAME, status_code=status.HTTP_422_UNPROCESSABLE_CONTENT
        )
    try:
        scan = await scan_github(roadmaps, github, username, per_hour=per_hour, now=now)
    except TooManyImports as exc:
        return _render_detected(
            request, error=str(exc), status_code=status.HTTP_429_TOO_MANY_REQUESTS
        )
    if scan.notice and not scan.repos:
        return _render_detected(request, error=scan.notice)  # 200: manual entry goes on
    return await run_in_threadpool(_render_scan, request, roadmaps, scan)


def _render_scan(request: Request, roadmaps: Roadmaps, scan: ImportScan) -> HTMLResponse:
    """The detected skills, each beside the developer's own rating if they have it."""
    detected = [DetectedEntry(row.skill, row.mine) for row in detected_rows(roadmaps, scan.repos)]
    return _render_detected(request, detected=detected, notice=scan.notice)


def _checked(
    graph: SkillGraph, key: str, level: str, years: str, *, add: bool, replace: bool
) -> Confirmation:
    """Validate one detected skill, named by its `key` ("id:<n>" or "custom:<name>")."""
    kind, _, value = key.partition(":")
    try:
        rating = parse_rating(level, years)
        if kind == "id":
            skill_id = graph_skill_id(graph, value)
            return Confirmation(rating, skill_id=skill_id, add=add, replace=replace)
        name = checked_custom_name(graph, value)
        return Confirmation(rating, custom_name=name, add=add, replace=replace)
    except ProfileError as exc:
        skill_id = whole_number(value, most=MAX_ROW_ID) if kind == "id" else None
        if skill_id is not None and skill_id in graph:
            label = graph[skill_id].name
        else:
            label = value or "A skill"
        raise ProfileError(f"{label}: {exc}") from exc


NOTHING_SELECTED = (
    "Select at least one skill that is not in your profile yet,"
    " or use the suggested values of one that is."
)
TOO_MANY_SELECTED = (
    f"Add at most {MAX_CONFIRMED_SKILLS} skills at once: untick some, and add them afterwards."
)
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


async def _use_suggested(request: Request) -> frozenset[str]:
    """The keys of the existing skills whose "Use suggested" radio is picked: the radio
    groups are named per skill, so they are read from the parsed form."""
    form = await request.form()
    return frozenset(
        name.removeprefix(CHOICE)
        for name, value in form.multi_items()
        if name.startswith(CHOICE) and value == "suggested"
    )


UseSuggested = Annotated[frozenset[str], Depends(_use_suggested)]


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
    use_suggested: UseSuggested = frozenset(),
) -> Response:
    """Add the `selected` detected skills that are new, and give the existing skills picked
    for "Use suggested" their suggested level and years, at once: every one is checked
    before any is stored, then the active roadmap is re-planned once, so one path version.
    A skill's `source` stays who first added it (#28): "github" for the new ones.

    `key`, `level` and `years` list every detected entry in the same order. A selected skill
    already in the profile is skipped, and "Use suggested" never adds one. HTMX replaces
    the detected list with the counts and swaps the skill list out of band; a plain form
    post (no JS) is redirected to the skill list. A refusal names the offending skill,
    shows in the skill list, and stores nothing.
    """
    keys, levels, all_years = key or [], level or [], years or []
    if not len(keys) == len(levels) == len(all_years):
        return _refused(request, roadmaps, models, today, MISMATCHED_ENTRIES)
    chosen = set(selected or ())
    try:
        confirmations = [
            _checked(
                roadmaps.graph, *entry, add=entry[0] in chosen, replace=entry[0] in use_suggested
            )
            for entry in zip(keys, levels, all_years, strict=True)
            if entry[0] in chosen | use_suggested
        ]
        if len(confirmations) > MAX_CONFIRMED_SKILLS:
            raise ProfileError(TOO_MANY_SELECTED)
        outcomes = Counter(outcome for outcome, _ in confirm_skills(roadmaps, confirmations))
        if not outcomes[Outcome.ADDED] and not outcomes[Outcome.REPLACED]:
            raise ProfileError(NOTHING_SELECTED)
    except ProfileError as exc:
        return _refused(request, roadmaps, models, today, str(exc))
    if not is_htmx(request):
        return RedirectResponse("/profile#skill-list", status.HTTP_303_SEE_OTHER)
    return templates.TemplateResponse(
        request,
        "partials/detected_bulk_confirmed.html",
        {
            "rows": profile_rows(roadmaps.session, roadmaps.graph, roadmaps.developer),
            "levels": list(Level),
            "count": outcomes[Outcome.ADDED],
            "updated": outcomes[Outcome.REPLACED],
            **site_header(roadmaps, today, NavItem.PROFILE),
            "header_oob": True,
        },
    )
