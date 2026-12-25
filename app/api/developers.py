"""The profile picker: choose or create a developer."""

from typing import Annotated

from fastapi import APIRouter, Form, HTTPException, Request, status
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from pydantic import BaseModel, EmailStr, Field, ValidationError, field_validator
from sqlalchemy.exc import IntegrityError
from sqlmodel import Session, col, select

from app.domain.profile import MAX_DISPLAY_NAME
from app.models import Developer
from app.roadmaps import Roadmaps
from app.web import (
    SESSION_KEY,
    DbSession,
    Graph,
    RowId,
    forget_developer,
    get_current_developer_id,
    templates,
)

router = APIRouter()


class NewDeveloper(BaseModel):
    display_name: Annotated[str, Field(min_length=1, max_length=MAX_DISPLAY_NAME)]
    email: EmailStr

    @field_validator("display_name", mode="before")
    @classmethod
    def strip_name(cls, value: str) -> str:
        return value.strip()

    @field_validator("email", mode="before")
    @classmethod
    def normalise_email(cls, value: str) -> str:
        return value.strip().lower()


ERROR_MESSAGES = {
    ("display_name", "string_too_short"): "Display name is required.",
    ("display_name", "string_too_long"): (
        f"Display name must be {MAX_DISPLAY_NAME} characters or fewer."
    ),
    ("email", None): "Enter a valid email address.",
}


def _render_picker(
    request: Request,
    session: Session,
    *,
    error: str | None = None,
    form: dict[str, str] | None = None,
    status_code: int = status.HTTP_200_OK,
) -> HTMLResponse:
    developers = session.exec(
        select(Developer).order_by(col(Developer.display_name), col(Developer.id))
    ).all()
    return templates.TemplateResponse(
        request,
        "picker.html",
        {"developers": developers, "error": error, "form": form},
        status_code=status_code,
    )


def _open_profile(request: Request, developer: Developer) -> RedirectResponse:
    forget_developer(request)  # another one may still be signed in
    request.session[SESSION_KEY] = developer.id
    return RedirectResponse("/profile", status_code=status.HTTP_303_SEE_OTHER)


@router.get("/", response_class=HTMLResponse)
def profile_picker(request: Request, session: DbSession, graph: Graph) -> Response:
    """Home: the signed-in developer's active roadmap, else their skill profile; signed
    out, the picker."""
    developer_id = get_current_developer_id(request)
    developer = session.get(Developer, developer_id) if developer_id is not None else None
    if developer is None:
        return _render_picker(request, session)
    active = Roadmaps(session, graph, developer).active()
    home = "/profile" if active is None else f"/roadmaps/{active.id}"
    return RedirectResponse(home, status_code=status.HTTP_303_SEE_OTHER)


@router.post("/developers")
def create_developer(
    request: Request,
    session: DbSession,
    display_name: Annotated[str, Form()] = "",
    email: Annotated[str, Form()] = "",
) -> Response:
    form = {"display_name": display_name, "email": email}

    def refuse(error: str) -> HTMLResponse:
        return _render_picker(
            request,
            session,
            error=error,
            form=form,
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
        )

    try:
        new = NewDeveloper.model_validate(form)
    except ValidationError as exc:
        error = exc.errors()[0]
        field = str(error["loc"][0])
        return refuse(ERROR_MESSAGES.get((field, error["type"])) or ERROR_MESSAGES[(field, None)])

    taken = f"A profile with the email {new.email} already exists: pick it from the list."
    if session.exec(select(Developer).where(Developer.email == new.email)).first():
        return refuse(taken)
    developer = Developer(display_name=new.display_name, email=new.email)
    session.add(developer)
    try:
        session.commit()
    except IntegrityError:  # a concurrent request took the email
        session.rollback()
        return refuse(taken)
    session.refresh(developer)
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
