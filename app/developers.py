"""Choosing or creating a developer without an account: local mode only.

What the profile picker and the JSON API share. A refused new developer raises `DeveloperRefused`
with the field and the message to show.
"""

from collections.abc import Sequence
from typing import Annotated, Literal, cast

from fastapi import Request
from pydantic import BaseModel, EmailStr, Field, ValidationError, field_validator
from sqlalchemy.exc import IntegrityError
from sqlmodel import Session, col, select

from app.domain.profile import MAX_DISPLAY_NAME
from app.models import Developer
from app.web import SESSION_KEY, forget_developer

type NewDeveloperField = Literal["display_name", "email"]


class DeveloperRefused(Exception):
    """A new developer that is refused: which field is wrong, and the message to show."""

    def __init__(self, field: NewDeveloperField, message: str) -> None:
        super().__init__(message)
        self.field: NewDeveloperField = field


class _NewDeveloper(BaseModel):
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


_ERROR_MESSAGES = {
    ("display_name", "string_too_short"): "Display name is required.",
    ("display_name", "string_too_long"): (
        f"Display name must be {MAX_DISPLAY_NAME} characters or fewer."
    ),
    ("email", None): "Enter a valid email address.",
}


def _checked(display_name: str, email: str) -> _NewDeveloper:
    try:
        return _NewDeveloper(display_name=display_name, email=email)
    except ValidationError as exc:
        error = exc.errors()[0]
        field = cast(NewDeveloperField, error["loc"][0])
        message = _ERROR_MESSAGES.get((field, error["type"])) or _ERROR_MESSAGES[(field, None)]
        raise DeveloperRefused(field, message) from exc


def all_developers(session: Session) -> Sequence[Developer]:
    """Every developer, by name."""
    return session.exec(
        select(Developer).order_by(col(Developer.display_name), col(Developer.id))
    ).all()


def create_developer(session: Session, display_name: str, email: str) -> Developer:
    """Store a new developer; a missing name, or an email that is wrong or taken, is refused."""
    new = _checked(display_name, email)
    taken = DeveloperRefused(
        "email", f"A profile with the email {new.email} already exists: pick it from the list."
    )
    if session.exec(select(Developer).where(Developer.email == new.email)).first():
        raise taken
    developer = Developer(display_name=new.display_name, email=new.email)
    session.add(developer)
    try:
        session.commit()
    except IntegrityError as exc:  # a concurrent request took the email
        session.rollback()
        raise taken from exc
    session.refresh(developer)
    return developer


def open_as(request: Request, developer: Developer) -> None:
    """Make `developer` the one signed in, whoever was before."""
    forget_developer(request)
    request.session[SESSION_KEY] = developer.id
