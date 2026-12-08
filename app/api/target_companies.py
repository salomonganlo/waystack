"""Target companies of a roadmap (#111): up to five, added and removed in the market panel.

A change searches nothing by itself: the answer asks for a new market snapshot, which
searches the companies with the market (D16). HTMX gets the gap view; a plain form post is
redirected back to the roadmap, or gets the whole page with the error (422).
"""

from datetime import date
from typing import Annotated

from fastapi import APIRouter, Form, HTTPException, Request, status
from fastapi.responses import RedirectResponse, Response

from app.api.roadmaps import owned_roadmap, render_gap_view
from app.domain.domains import optional_domain
from app.domain.target_companies import checked_board, checked_company_name
from app.htmx import is_htmx
from app.models import Roadmap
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
    board: Annotated[str, Form()] = "",
) -> Response:
    """Name a target company, with its domain and its job board if the developer knows
    them; a sixth is refused, and a company already named is kept as it is."""
    roadmap = owned_roadmap(roadmaps, roadmap_id)
    try:
        company = checked_company_name(name)
        company_domain = optional_domain(domain)
        company_board = checked_board(board)
    except ValueError as exc:
        return _answer(request, roadmaps, roadmap, today, str(exc))
    error = roadmaps.add_target_company(roadmap, company, company_domain, company_board)
    return _answer(request, roadmaps, roadmap, today, error)


@router.post("/{company_id}/delete")
def remove_company(
    request: Request, roadmaps: CurrentRoadmaps, today: Today, roadmap_id: RowId, company_id: RowId
) -> Response:
    """Remove one target company (a POST, so a plain form can send it)."""
    roadmap = owned_roadmap(roadmaps, roadmap_id)
    if not roadmaps.remove_target_company(roadmap, company_id):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "No such target company.")
    return _answer(request, roadmaps, roadmap, today)
