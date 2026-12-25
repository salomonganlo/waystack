"""Models that several JSON API resources share."""

from collections.abc import Callable
from datetime import UTC, datetime
from typing import Annotated, Self, cast

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, field_validator

from app.domain.gap import CustomSkillRef, SkillKey
from app.domain.progress import Progress


def _in_utc(moment: datetime) -> datetime:
    """The database may give back a time without its zone; every stored time is UTC."""
    return moment.replace(tzinfo=UTC) if moment.tzinfo is None else moment.astimezone(UTC)


UtcDatetime = Annotated[datetime, AfterValidator(_in_utc)]


def _check_storable(value: object) -> None:
    """Refuse a value that is or lists text the database cannot hold, though JSON can spell it:
    half of a surrogate pair (`"\\ud800"`), which is not UTF-8, or a NUL character, which
    Postgres does not store."""
    if isinstance(value, str):
        if "\x00" in value:
            raise ValueError("this text holds a NUL character")
        try:
            value.encode()
        except UnicodeEncodeError as exc:
            raise ValueError("this text holds a character that is not valid Unicode") from exc
    elif isinstance(value, list):
        for item in cast(list[object], value):
            _check_storable(item)


class RequestModel(BaseModel):
    """A request body: an unknown field is refused, so a typo never passes silently, and so
    is text that cannot be stored or answered (see `_check_storable`)."""

    model_config = ConfigDict(extra="forbid")

    @field_validator("*", mode="before")
    @classmethod
    def text_is_storable(cls, value: object) -> object:
        _check_storable(value)
        return value


class SkillRef(BaseModel):
    """A skill: exactly one of `skill_id` and `custom_skill_id` is set."""

    skill_id: int | None = Field(description="Its ID in the skill graph.")
    custom_skill_id: int | None = Field(description="Its ID when it is not in the skill graph.")
    label: str = Field(
        description="Its name, after those of its parents.", examples=["Python › FastAPI"]
    )

    @classmethod
    def of(cls, skill: SkillKey, label: Callable[[SkillKey], str]) -> Self:
        match skill:
            case CustomSkillRef(id=custom_skill_id):
                return cls(skill_id=None, custom_skill_id=custom_skill_id, label=label(skill))
            case skill_id:
                return cls(skill_id=skill_id, custom_skill_id=None, label=label(skill))


class ProgressOut(BaseModel):
    """How far along a path is."""

    done: int = Field(description="Steps done.")
    total: int = Field(description="Steps in all; 0 before the path is first made.")
    percent: int
    complete: bool

    @classmethod
    def of(cls, progress: Progress) -> Self:
        return cls(
            done=progress.done,
            total=progress.total,
            percent=progress.percent,
            complete=progress.complete,
        )
