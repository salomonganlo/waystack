"""Goal templates: ready-made goals, each a list of target skills with levels and priorities.

The data is hand-written JSON. It is validated once at startup against the skill graph,
so a typo in a skill id stops the app with a clear message instead of a wrong gap.
"""

import re
from collections import Counter
from collections.abc import Iterable
from pathlib import Path
from typing import Annotated, Self

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, ValidationError, model_validator

from app.domain.gap import TargetSkill
from app.domain.profile import GoalType
from app.domain.skill_graph import SkillGraph


class GoalTemplateError(ValueError):
    """The goal template file is invalid (bad shape, unknown skill, repeated skill)."""


class GoalTemplate(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    id: str
    name: str
    goal_type: GoalType = GoalType.ROLE
    keywords: Annotated[tuple[str, ...], Field(min_length=1)]  # matched by free-text goals
    targets: Annotated[tuple[TargetSkill, ...], Field(min_length=1)]

    @model_validator(mode="after")
    def each_skill_once(self) -> Self:
        counts = Counter(target.skill_id for target in self.targets)
        if repeated := [skill_id for skill_id, count in counts.items() if count > 1]:
            raise ValueError(f"goal template {self.id!r} lists skill {repeated[0]} twice")
        return self


_TEMPLATES = TypeAdapter(list[GoalTemplate])


def load_goal_templates(path: Path, graph: SkillGraph) -> dict[str, GoalTemplate]:
    """Read and check the goal templates, by id in file order; raise `GoalTemplateError`."""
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
    by_id = {template.id: template for template in templates}
    if len(by_id) < len(templates):
        raise GoalTemplateError(f"{path.name}: two goal templates share an id")
    return by_id


def closest_template(goal_text: str, templates: Iterable[GoalTemplate]) -> GoalTemplate | None:
    """The template whose keywords appear most often as whole words in `goal_text`.

    A tie goes to the first template; no keyword at all gives None.
    """
    text = goal_text.casefold()
    best, best_matches = None, 0
    for template in templates:
        matches = sum(_has_word(text, keyword.casefold()) for keyword in template.keywords)
        if matches > best_matches:
            best, best_matches = template, matches
    return best


def _has_word(text: str, word: str) -> bool:
    """`word` stands alone in `text`: "api" is in "an api" but not in "rapid" or "apis"."""
    return re.search(rf"(?<!\w){re.escape(word)}(?!\w)", text) is not None
