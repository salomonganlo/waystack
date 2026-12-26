"""JSON API: the browser's session, for the website: who is signed in, and the token its writes
send. It answers signed out too. The profile picker's routes are for local mode only: the hosted
site doesn't have them (`install_api`)."""

from typing import Annotated, Literal, Self

from fastapi import APIRouter, Depends, Request, status
from pydantic import BaseModel, Field

from app.api.v1.dependencies import cookie_only
from app.api.v1.problems import (
    INVALID_REQUEST,
    NOT_FOUND,
    NOT_SIGNED_IN,
    WRITE_PROBLEMS,
    ProblemError,
    invalid,
    problem_responses,
)
from app.api.v1.schemas import RequestModel
from app.config import AppMode
from app.csrf import csrf_token
from app.developers import DeveloperRefused, all_developers, create_developer, open_as
from app.models import Developer
from app.web import (
    MAX_ROW_ID,
    DbSession,
    SessionAccountHolder,
    SessionDeveloper,
    forget_developer,
)

type Opens = Literal["nothing", "account", "everything"]

router = APIRouter(
    tags=["Session"],
    dependencies=[Depends(cookie_only)],
    responses=problem_responses(NOT_SIGNED_IN, INVALID_REQUEST),
)
picker = APIRouter(
    tags=["Session"],
    dependencies=[Depends(cookie_only)],
    responses=problem_responses(NOT_SIGNED_IN, INVALID_REQUEST),
)


class DeveloperOut(BaseModel):
    """A developer, as the header names them."""

    id: int
    display_name: str

    @classmethod
    def of(cls, developer: Developer) -> Self:
        assert developer.id is not None  # a stored developer
        return cls(id=developer.id, display_name=developer.display_name)


class SessionOut(BaseModel):
    """What the website needs to know before it shows a page."""

    mode: AppMode = Field(
        description="`local`: anyone chooses a developer. `hosted`: people sign in."
    )
    csrf_token: str = Field(description="What every write sends in `X-CSRF-Token`.")
    opens: Opens = Field(
        description="`nothing` when signed out. `account` opens only the routes under"
        " `/account`: Waystack refuses the person's email of now, but they keep a way to their"
        " data."
    )
    developer: DeveloperOut | None = Field(description="Who is signed in, if anyone.")


@router.get("/session", operation_id="get_session")
def show_session(
    request: Request, developer: SessionDeveloper, holder: SessionAccountHolder
) -> SessionOut:
    """Who is signed in, and the session's token, made on first use."""
    opens: Opens = "everything" if developer else "account" if holder else "nothing"
    return SessionOut(
        mode=request.app.state.app_mode,
        csrf_token=csrf_token(request),
        opens=opens,
        developer=DeveloperOut.of(holder.developer) if holder else None,
    )


class PickableDeveloper(DeveloperOut):
    """A developer in the profile picker."""

    email: str | None

    @classmethod
    def of(cls, developer: Developer) -> Self:
        assert developer.id is not None  # a stored developer
        return cls(id=developer.id, display_name=developer.display_name, email=developer.email)


class NewDeveloper(RequestModel):
    """Someone who has no profile yet."""

    display_name: str
    email: str = Field(examples=["ada@example.com"])


class ChosenDeveloper(RequestModel):
    """The developer to sign in as."""

    developer_id: Annotated[int, Field(strict=True, ge=1, le=MAX_ROW_ID)]


@picker.get("/developers", operation_id="list_developers")
def list_developers(session: DbSession) -> list[PickableDeveloper]:
    """Every developer, by name. Local mode only."""
    return [PickableDeveloper.of(developer) for developer in all_developers(session)]


@picker.post(
    "/developers",
    operation_id="create_developer",
    status_code=status.HTTP_201_CREATED,
    responses=problem_responses(*WRITE_PROBLEMS),
)
def create(request: Request, session: DbSession, new: NewDeveloper) -> PickableDeveloper:
    """Create a developer and sign in as them. Local mode only."""
    try:
        developer = create_developer(session, new.display_name, new.email)
    except DeveloperRefused as refused:
        raise invalid(f"body.{refused.field}", str(refused)) from refused
    open_as(request, developer)
    return PickableDeveloper.of(developer)


@picker.put(
    "/session/developer",
    operation_id="choose_developer",
    responses=problem_responses(*WRITE_PROBLEMS, NOT_FOUND),
)
def choose_developer(request: Request, session: DbSession, chosen: ChosenDeveloper) -> DeveloperOut:
    """Sign in as this developer, in place of whoever was. Local mode only."""
    developer = session.get(Developer, chosen.developer_id)
    if developer is None:
        raise ProblemError(NOT_FOUND, "No such developer.")
    open_as(request, developer)
    return DeveloperOut.of(developer)


@picker.delete(
    "/session/developer",
    operation_id="leave_developer",
    status_code=status.HTTP_204_NO_CONTENT,
    responses=problem_responses(*WRITE_PROBLEMS),
)
def leave_developer(request: Request) -> None:
    """Sign the developer out, to pick another. The session's CSRF token stays; nothing else of
    them does (#207). Local mode only."""
    forget_developer(request)
