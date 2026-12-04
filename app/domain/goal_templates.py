"""Goal templates: ready-made goals, each a list of target skills with levels and priorities.

The data is hand-written JSON. It is validated once at startup against the skill graph,
so a typo in a skill id stops the app with a clear message instead of a wrong gap.
"""

from collections import Counter
from enum import StrEnum
from pathlib import Path
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, ValidationError

from app.domain.gap import TargetSkill
from app.domain.skill_graph import SkillGraph


class GoalType(StrEnum):
    """What a goal aims at: a role, a project or a new stack."""

    ROLE = "role"
    PROJECT = "project"
    NEW_STACK = "new stack"


class GoalTemplateError(ValueError):
    """The goal template file is invalid (bad shape, unknown skill, repeated skill)."""


class GoalTemplate(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    id: str
    name: str
    keywords: Annotated[tuple[str, ...], Field(min_length=1)]
    targets: Annotated[tuple[TargetSkill, ...], Field(min_length=1)]


_TEMPLATES = TypeAdapter(list[GoalTemplate])


def load_goal_templates(path: Path, graph: SkillGraph) -> list[GoalTemplate]:
    """Read and check the goal templates; raise `GoalTemplateError` on any problem."""
    try:
        templates = _TEMPLATES.validate_json(path.read_bytes())
    except ValidationError as exc:
        raise GoalTemplateError(f"{path.name}: invalid goal template data: {exc}") from exc

    for template in templates:
        for target in template.targets:
            if target.skill_id not in graph:
                raise GoalTemplateError(
                    f"{path.name}: goal template {template.id!r} targets skill id"
                    f" {target.skill_id}, which is not in the skill graph"
                )
        counts = Counter(target.skill_id for target in template.targets)
        if repeated := [skill_id for skill_id, count in counts.items() if count > 1]:
            raise GoalTemplateError(
                f"{path.name}: goal template {template.id!r} lists skill {repeated[0]} twice"
            )
    if repeated := [key for key, n in Counter(t.id for t in templates).items() if n > 1]:
        raise GoalTemplateError(f"{path.name}: goal template id {repeated[0]!r} is used twice")
    return templates
