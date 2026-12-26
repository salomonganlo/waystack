"""The profile picker: choose or create a developer. Local mode only: on the hosted site people
sign in (`app/api/accounts.py`)."""

from typing import Annotated

from fastapi import APIRouter, Form, HTTPException, Request, status
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from sqlmodel import Session

from app.developers import DeveloperRefused, all_developers, create_developer, open_as
from app.models import Developer
from app.web import (
    DbSession,
    Graph,
    RowId,
    forget_developer,
    get_current_developer_id,
    open_home,
    templates,
)

router = APIRouter()


def _render_picker(
    request: Request,
    session: Session,
    *,
    error: str | None = None,
    form: dict[str, str] | None = None,
    status_code: int = status.HTTP_200_OK,
) -> HTMLResponse:
    return templates.TemplateResponse(
        request,
        "picker.html",
        {"developers": all_developers(session), "error": error, "form": form},
        status_code=status_code,
    )


def _open_profile(request: Request, developer: Developer) -> RedirectResponse:
    open_as(request, developer)
    return RedirectResponse("/profile", status_code=status.HTTP_303_SEE_OTHER)


@router.get("/", response_class=HTMLResponse)
def profile_picker(request: Request, session: DbSession, graph: Graph) -> Response:
    """Home: the signed-in developer's active roadmap, else their skill profile; signed
    out, the picker."""
    developer_id = get_current_developer_id(request)
    developer = session.get(Developer, developer_id) if developer_id is not None else None
    if developer is None:
        return _render_picker(request, session)
    return open_home(session, graph, developer)


@router.post("/developers")
def create(
    request: Request,
    session: DbSession,
    display_name: Annotated[str, Form()] = "",
    email: Annotated[str, Form()] = "",
) -> Response:
    try:
        developer = create_developer(session, display_name, email)
    except DeveloperRefused as refused:
        return _render_picker(
            request,
            session,
            error=str(refused),
            form={"display_name": display_name, "email": email},
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
        )
    return _open_profile(request, developer)


@router.post("/developers/switch")
def switch_developer(request: Request) -> RedirectResponse:
    """Sign the developer out (the session forgets them and their pending notices; its CSRF
    token stays) and go back to the picker: a plain form post, so it works without JavaScript."""
    forget_developer(request)
    return RedirectResponse("/", status_code=status.HTTP_303_SEE_OTHER)


@router.post("/developers/{developer_id}/select")
def select_developer(request: Request, session: DbSession, developer_id: RowId) -> Response:
    developer = session.get(Developer, developer_id)
    if developer is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "No such developer.")
    return _open_profile(request, developer)
