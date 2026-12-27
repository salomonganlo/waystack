"""JSON API: the skill map, which is the skill graph by where the developer stands."""

from typing import Self

from fastapi import APIRouter
from pydantic import BaseModel, Field

from app.api.v1.dependencies import ApiRoadmaps
from app.api.v1.header import HeaderRoadmap
from app.api.v1.schemas import SkillRef
from app.domain.profile import Level
from app.domain.skill_map import MapNode, SkillMark, SkillState
from app.skill_map import current_skill_map

router = APIRouter(tags=["Skill profile"])


class SkillMarkOut(BaseModel):
    """Where the developer stands on one skill."""

    state: SkillState = Field(
        description="`to learn` or `done` by a step of the active roadmap, `known` when it is in"
        " the skill profile, else `not needed`; the first that applies."
    )
    level: Level | None = Field(description="In the skill profile, if it is there.")
    target_level: Level | None = Field(description="Of the step that closes it, if any.")
    step: int | None = Field(description="The position of that step in the active roadmap.")

    @staticmethod
    def of_mark(mark: SkillMark) -> "SkillMarkOut":
        return SkillMarkOut(
            state=mark.state, level=mark.level, target_level=mark.target, step=mark.step
        )


class MapSkillOut(SkillMarkOut):
    """A skill of the skill graph, with the skills below it."""

    skill_id: int
    name: str = Field(examples=["FastAPI"])
    children: list["MapSkillOut"] = Field(description="By name.")

    @classmethod
    def of(cls, node: MapNode) -> Self:
        return cls(
            skill_id=node.skill.id,
            name=node.skill.name,
            children=[MapSkillOut.of(child) for child in node.children],
            **dict(SkillMarkOut.of_mark(node.mark)),
        )


class MapCustomSkillOut(SkillMarkOut):
    """A custom skill: it is outside the skill graph."""

    skill: SkillRef


class SkillCounts(BaseModel):
    """How many skills, custom ones included, are in each state."""

    known: int
    to_learn: int
    done: int


class SkillMapOut(BaseModel):
    """The whole skill graph, by where the developer stands."""

    active_roadmap: HeaderRoadmap | None = Field(
        description="What the skills to learn are for; without one, skills are only known or"
        " not needed."
    )
    counts: SkillCounts
    trees: list[MapSkillOut] = Field(
        description="The trees with a skill that is known, to learn or done, by name."
    )
    rest: list[MapSkillOut] = Field(description="The other trees, by name.")
    custom_skills: list[MapCustomSkillOut]


@router.get("/skill-map", operation_id="get_skill_map")
def get_skill_map(roadmaps: ApiRoadmaps) -> SkillMapOut:
    """The skill graph by where the developer stands, against their skill profile and the
    active roadmap's path. Like reading the header, this first re-plans that path when the
    profile or the gap changed."""
    active, found = current_skill_map(roadmaps)
    label = roadmaps.labeller(skill for skill, _ in found.custom)
    counts = found.counts
    return SkillMapOut(
        active_roadmap=HeaderRoadmap.of(active) if active else None,
        counts=SkillCounts(
            known=counts[SkillState.KNOWN],
            to_learn=counts[SkillState.TO_LEARN],
            done=counts[SkillState.DONE],
        ),
        trees=[MapSkillOut.of(root) for root in found.trees],
        rest=[MapSkillOut.of(root) for root in found.rest],
        custom_skills=[
            MapCustomSkillOut(skill=SkillRef.of(skill, label), **dict(SkillMarkOut.of_mark(mark)))
            for skill, mark in found.custom
        ],
    )
