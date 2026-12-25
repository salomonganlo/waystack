"""JSON API: the developer's own changes to a roadmap's gap: add a skill, exclude one, undo.

Each answers with the new gap. The path follows when it is next read, as after any change.
"""

from typing import Annotated, Self

from fastapi import APIRouter
from pydantic import ConfigDict, Field, model_validator

from app.api.v1.dependencies import ApiRoadmaps, OwnRoadmap
from app.api.v1.paths import GapOut, gap_out
from app.api.v1.problems import (
    NOT_FOUND,
    TOO_MANY_STEPS,
    WRITE_PROBLEMS,
    ProblemError,
    invalid,
    problem_responses,
)
from app.api.v1.schemas import RequestModel
from app.domain.gap import CustomSkillRef, GapAdjustment, SkillKey
from app.domain.profile import MAX_CUSTOM_NAME, Level
from app.gap_changes import exclude_from_gap, find_adjustment, skill_named
from app.roadmaps import Roadmaps
from app.skill_profile import ProfileError, graph_skill_id
from app.web import RowId

router = APIRouter(
    prefix="/roadmaps/{roadmap_id}/gap",
    tags=["Gap analysis"],
    responses=problem_responses(*WRITE_PROBLEMS, NOT_FOUND),
)

GraphSkillId = Annotated[int, Field(strict=True, description="Its ID in the skill graph.")]


class GapAddition(RequestModel):
    """A skill to add to the gap: exactly one of `skill_id` and `name`."""

    model_config = ConfigDict(
        json_schema_extra={
            "examples": [
                {"skill_id": 430, "level": "Intermediate"},
                {"name": "Rust", "level": "Beginner"},
            ]
        }
    )

    skill_id: GraphSkillId | None = None
    name: str | None = Field(
        default=None,
        description="The name of a graph skill, which it then means, or of a custom skill, in"
        f" 1 to {MAX_CUSTOM_NAME} characters.",
    )
    level: Level = Field(description="The level to reach.")

    @model_validator(mode="after")
    def names_one_skill(self) -> Self:
        if (self.skill_id is None) == (self.name is None):
            raise ValueError("give exactly one of skill_id and name")
        return self

    def skill(self, roadmaps: Roadmaps) -> SkillKey:
        """The skill meant; a custom skill is stored if new."""
        try:
            if self.skill_id is not None:
                return graph_skill_id(roadmaps.graph, self.skill_id)
            return skill_named(roadmaps, self.name or "")
        except ProfileError as exc:
            field = "name" if self.skill_id is None else "skill_id"
            raise invalid(f"body.{field}", str(exc)) from exc


class GapExclusion(RequestModel):
    """A skill to leave out of the gap: exactly one of its IDs, as the gap gives it."""

    model_config = ConfigDict(json_schema_extra={"examples": [{"skill_id": 13}]})

    skill_id: GraphSkillId | None = None
    custom_skill_id: int | None = Field(
        default=None, strict=True, description="Its ID when it is not in the skill graph."
    )

    @model_validator(mode="after")
    def names_one_skill(self) -> Self:
        if (self.skill_id is None) == (self.custom_skill_id is None):
            raise ValueError("give exactly one of skill_id and custom_skill_id")
        return self


def _within_limit(refused: str | None) -> None:
    """Answer a change that the path's step limit `refused`."""
    if refused:
        raise ProblemError(TOO_MANY_STEPS, refused)


@router.post(
    "/additions", operation_id="add_gap_skill", responses=problem_responses(TOO_MANY_STEPS)
)
def add_gap_skill(roadmaps: ApiRoadmaps, roadmap: OwnRoadmap, addition: GapAddition) -> GapOut:
    """Add a skill to the gap at a level, or change the level of one that is in it. The
    parents of a graph skill follow."""
    adjustment = GapAdjustment.add(addition.skill(roadmaps), addition.level)
    _within_limit(roadmaps.add_adjustment(roadmap, adjustment))
    return gap_out(roadmaps, roadmap)


@router.post("/exclusions", operation_id="exclude_gap_skill")
def exclude_gap_skill(
    roadmaps: ApiRoadmaps, roadmap: OwnRoadmap, exclusion: GapExclusion
) -> GapOut:
    """Leave a skill of the gap out of it; a mandatory one is refused."""
    if exclusion.custom_skill_id is not None:
        field, skill = "custom_skill_id", CustomSkillRef(exclusion.custom_skill_id)
    else:
        field, skill = "skill_id", exclusion.skill_id
    if refused := exclude_from_gap(roadmaps, roadmap, skill):
        raise invalid(f"body.{field}", refused)
    return gap_out(roadmaps, roadmap)


@router.delete(
    "/adjustments/{adjustment_id}",
    operation_id="undo_gap_adjustment",
    responses=problem_responses(TOO_MANY_STEPS),
)
def undo_gap_adjustment(roadmaps: ApiRoadmaps, roadmap: OwnRoadmap, adjustment_id: RowId) -> GapOut:
    """Undo one of the developer's changes; the skill's change before it, if any, counts
    again. Bringing an excluded skill back can be refused by the step limit."""
    adjustment = find_adjustment(roadmaps, roadmap, adjustment_id)
    if adjustment is None:
        raise ProblemError(NOT_FOUND, "No such gap adjustment.")
    _within_limit(roadmaps.undo_adjustment(roadmap, adjustment))
    return gap_out(roadmaps, roadmap)
