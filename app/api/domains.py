"""Domain experience on the skill profile: domains the developer has worked in, with whole
years, shared by all their roadmaps. It never changes a step estimate, so nothing re-plans.

Plain form posts work without JavaScript (a redirect back to the profile, or the whole page
with the error); HTMX gets the re-rendered list partial.
"""

from datetime import date
from typing import Annotated

from fastapi import APIRouter, Form, HTTPException, Request, status
from fastapi.responses import RedirectResponse, Response
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlmodel import col

from app.api.profile import SettingsCard, domain_rows, render_profile
from app.domain.domains import checked_domain, domain_key
from app.domain.profile import YEARS_ERROR, parse_years
from app.htmx import is_htmx
from app.models import DomainExperience
from app.roadmaps import Roadmaps
from app.web import ConfiguredModels, CurrentRoadmaps, RowId, Today, templates

router = APIRouter(prefix="/profile/domains")


def _answer(
    request: Request,
    roadmaps: Roadmaps,
    models: ConfiguredModels,
    today: date,
    error: str | None = None,
) -> Response:
    """The domain list partial for HTMX; for a plain form post, a redirect back to the
    profile, or the whole page with the `error` (422)."""
    if is_htmx(request):
        return templates.TemplateResponse(
            request,
            "partials/domain_list.html",
            {
                "domain_rows": domain_rows(roadmaps.session, roadmaps.developer),
                "domain_error": error,
                "open_card": SettingsCard.DOMAINS,
            },
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT if error else status.HTTP_200_OK,
        )
    if error:
        return render_profile(
            request,
            roadmaps,
            models,
            today,
            status.HTTP_422_UNPROCESSABLE_CONTENT,
            domain_error=error,
        )
    return RedirectResponse("/profile?open=domains#domain-experience", status.HTTP_303_SEE_OTHER)


@router.post("")
def add_domain(
    request: Request,
    roadmaps: CurrentRoadmaps,
    models: ConfiguredModels,
    today: Today,
    domain: Annotated[str, Form()] = "",
    years: Annotated[str, Form()] = "",
) -> Response:
    """Add a domain with its years, or update the years of the one the developer has."""
    try:
        name = checked_domain(domain)
    except ValueError as exc:
        return _answer(request, roadmaps, models, today, str(exc))
    try:
        whole_years = parse_years(years)
    except ValueError:
        return _answer(request, roadmaps, models, today, YEARS_ERROR)
    session = roadmaps.session
    # ON CONFLICT DO UPDATE: when another request stored the domain first, the last years win.
    session.exec(
        sqlite_insert(DomainExperience)
        .values(
            developer_id=roadmaps.developer.id,
            domain=name,
            domain_key=domain_key(name),
            years=whole_years,
        )
        .on_conflict_do_update(
            index_elements=[col(DomainExperience.developer_id), col(DomainExperience.domain_key)],
            set_={"years": whole_years},
        )
    )
    session.commit()
    return _answer(request, roadmaps, models, today)


def _owned(roadmaps: Roadmaps, row_id: int) -> DomainExperience:
    """A row of this developer's domain experience; any other id is "not found"."""
    experience = roadmaps.session.get(DomainExperience, row_id)
    if experience is None or experience.developer_id != roadmaps.developer.id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "No such domain in your profile.")
    return experience


@router.post("/{row_id}")
def edit_domain(
    request: Request,
    roadmaps: CurrentRoadmaps,
    models: ConfiguredModels,
    today: Today,
    row_id: RowId,
    years: Annotated[str, Form()] = "",
) -> Response:
    """Change the years of one domain."""
    experience = _owned(roadmaps, row_id)
    try:
        experience.years = parse_years(years)
    except ValueError:
        return _answer(request, roadmaps, models, today, YEARS_ERROR)
    roadmaps.session.add(experience)
    roadmaps.session.commit()
    return _answer(request, roadmaps, models, today)


@router.post("/{row_id}/delete")
def remove_domain(
    request: Request,
    roadmaps: CurrentRoadmaps,
    models: ConfiguredModels,
    today: Today,
    row_id: RowId,
) -> Response:
    """Remove one domain from the profile (a POST, so a plain form can send it)."""
    roadmaps.session.delete(_owned(roadmaps, row_id))
    roadmaps.session.commit()
    return _answer(request, roadmaps, models, today)
