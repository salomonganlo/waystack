"""Models that several JSON API resources share."""

from collections.abc import Callable
from typing import Self

from pydantic import BaseModel, ConfigDict, Field

from app.domain.gap import CustomSkillRef, SkillKey


class RequestModel(BaseModel):
    """A request body: an unknown field is refused, so a typo never passes silently."""

    model_config = ConfigDict(extra="forbid")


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
