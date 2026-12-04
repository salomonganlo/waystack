"""The developer's skill profile."""

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse

from app.web import CurrentDeveloper, templates

router = APIRouter(prefix="/profile")


@router.get("", response_class=HTMLResponse)
async def skill_profile(request: Request, developer: CurrentDeveloper) -> HTMLResponse:
    return templates.TemplateResponse(request, "profile.html", {"developer": developer})
