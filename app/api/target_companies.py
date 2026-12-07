"""Target companies of a roadmap (#111): up to five, added and removed in the market panel.

A change searches nothing by itself: the answer asks for a new market snapshot, which
searches the companies with the market (D16). HTMX gets the gap view; a plain form post is
redirected back to the roadmap, or gets the whole page with the error (422).
"""

from datetime import date
from typing import Annotated

from fastapi import APIRouter, Form, HTTPException, Request, status
from fastapi.responses import RedirectResponse, Response
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlmodel import func, select

from app.api.roadmaps import owned_roadmap, render_gap_view
from app.domain.domains import optional_domain
from app.domain.target_companies import (
    MAX_TARGET_COMPANIES,
    TOO_MANY_COMPANIES,
    checked_company_name,
    company_key,
)
from app.htmx import is_htmx
from app.models import Roadmap, TargetCompany
from app.roadmaps import Roadmaps
from app.web import CurrentRoadmaps, RowId, Today

router = APIRouter(prefix="/roadmaps/{roadmap_id}/target-companies")


def _answer(
    request: Request,
    roadmaps: Roadmaps,
    roadmap: Roadmap,
    today: date,
    error: str | None = None,
) -> Response:
    if error or is_htmx(request):
        return render_gap_view(
            request,
            roadmaps,
            roadmap,
            today,
            page=not is_htmx(request),
            error=error,
            ask_market=not error,
        )
    return RedirectResponse(f"/roadmaps/{roadmap.id}#market", status.HTTP_303_SEE_OTHER)


@router.post("")
def add_company(
    request: Request,
    roadmaps: CurrentRoadmaps,
    today: Today,
    roadmap_id: RowId,
    name: Annotated[str, Form()] = "",
    domain: Annotated[str, Form()] = "",
) -> Response:
    """Name a target company, with its domain if the developer knows it; a sixth is
    refused, and a company already named is kept as it is."""
    roadmap = owned_roadmap(roadmaps, roadmap_id)
    try:
        company = checked_company_name(name)
        company_domain = optional_domain(domain)
    except ValueError as exc:
        return _answer(request, roadmaps, roadmap, today, str(exc))
    session = roadmaps.session
    named = session.exec(select(func.count()).where(TargetCompany.roadmap_id == roadmap.id)).one()
    if named >= MAX_TARGET_COMPANIES:
        return _answer(request, roadmaps, roadmap, today, TOO_MANY_COMPANIES)
    session.exec(
        sqlite_insert(TargetCompany)
        .values(
            roadmap_id=roadmap.id,
            name=company,
            name_key=company_key(company),
            domain=company_domain,
        )
        .on_conflict_do_nothing()
    )
    session.commit()
    return _answer(request, roadmaps, roadmap, today)


@router.post("/{company_id}/delete")
def remove_company(
    request: Request, roadmaps: CurrentRoadmaps, today: Today, roadmap_id: RowId, company_id: RowId
) -> Response:
    """Remove one target company (a POST, so a plain form can send it)."""
    roadmap = owned_roadmap(roadmaps, roadmap_id)
    company = roadmaps.session.get(TargetCompany, company_id)
    if company is None or company.roadmap_id != roadmap.id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "No such target company.")
    roadmaps.session.delete(company)
    roadmaps.session.commit()
    return _answer(request, roadmaps, roadmap, today)
