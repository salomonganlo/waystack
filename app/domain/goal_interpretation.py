"""Goal interpretation: what the LLM may answer for a free-text goal, and how that answer
is checked against the skill graph before it becomes target skills. Pure: no I/O.

The LLM answers with skill-graph ids (or custom skill names for skills outside the
graph) and target levels. Unknown ids, invalid levels and empty suggestions are dropped,
a skill counts once, and at most `MAX_TARGETS` remain, highest priority first. Nothing
valid left is a failure, so the caller falls back to a goal template.
"""

from dataclasses import dataclass

from pydantic import BaseModel, Field

from app.domain.profile import MAX_CUSTOM_NAME, Level
from app.domain.skill_graph import SkillGraph, skill_name_key
from app.domain.unusable_answer import UnusableAnswer

MAX_TARGETS = 15


class SuggestedTarget(BaseModel):
    """One target skill for the goal: a skill-graph id, or a custom skill name."""

    skill_id: int | None = Field(
        default=None, description="Id of the skill in the skill graph, when it is listed there."
    )
    custom_skill: str | None = Field(
        default=None, description="Name of a skill that is not in the skill graph, e.g. Rust."
    )
    # A plain string, so one bad level drops one target instead of the whole answer.
    level: str = Field(description="Target level: Beginner, Intermediate, Advanced or Expert.")
    priority: int = Field(default=1, description="1 for what to learn first, then 2, 3...")


class GoalInterpretation(BaseModel):
    """The target skills a developer needs to reach their goal."""

    targets: list[SuggestedTarget] = Field(
        description=f"The skills the goal requires, at most {MAX_TARGETS}."
    )


@dataclass(frozen=True, slots=True)
class GoalTarget:
    """A checked target skill: a skill-graph id, or the name of a custom skill."""

    skill: int | str
    level: Level
    priority: int


class InvalidInterpretation(UnusableAnswer):
    """The LLM's answer holds no usable target skill."""


def validated_targets(answer: GoalInterpretation, graph: SkillGraph) -> tuple[GoalTarget, ...]:
    """The usable targets of `answer`, by priority; raise `InvalidInterpretation` if none."""
    levels = {level.casefold(): level for level in Level}
    targets: dict[int | str, GoalTarget] = {}
    for suggestion in answer.targets:
        level = levels.get(suggestion.level.strip().casefold())
        skill = _skill(suggestion, graph)
        if level is None or skill is None:
            continue
        key = skill_name_key(skill) if isinstance(skill, str) else skill
        targets.setdefault(key, GoalTarget(skill, level, max(suggestion.priority, 1)))
    if not targets:
        raise InvalidInterpretation("no valid target skill")
    return tuple(sorted(targets.values(), key=lambda target: target.priority)[:MAX_TARGETS])


def _skill(suggestion: SuggestedTarget, graph: SkillGraph) -> int | str | None:
    """The graph id or custom skill name the suggestion stands for; None if unusable.

    A custom name that is a graph skill's name stands for that graph skill.
    """
    if suggestion.skill_id is not None:
        return suggestion.skill_id if suggestion.skill_id in graph else None
    name = " ".join((suggestion.custom_skill or "").split())
    if not name or len(name) > MAX_CUSTOM_NAME:
        return None
    graph_skill = graph.find_by_name(name)
    return graph_skill.id if graph_skill else name
