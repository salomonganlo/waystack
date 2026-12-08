"""The skill map: the skill graph shown by where one developer stands on each skill. Pure.

A skill is to learn when a pending step of the active roadmap's latest path version
closes it, done when a done step did, known when it is in the skill profile, and not
needed otherwise; the first that applies wins.
"""

from collections import Counter
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from enum import StrEnum
from typing import Protocol

from app.domain.gap import CustomSkillRef, SkillKey
from app.domain.path import StepStatus
from app.domain.profile import Level
from app.domain.skill_graph import Skill, SkillGraph


class SkillState(StrEnum):
    KNOWN = "known"
    TO_LEARN = "to learn"
    DONE = "done"
    NOT_NEEDED = "not needed"


class MapStep(Protocol):
    """A step of the active roadmap's path, as the map reads it."""

    @property
    def skill(self) -> SkillKey: ...
    @property
    def position(self) -> int: ...
    @property
    def target_level(self) -> Level: ...
    @property
    def status(self) -> StepStatus: ...


@dataclass(frozen=True, slots=True)
class SkillMark:
    """Where the developer stands on one skill: its state, profile level, and the target
    level and position of the step that closes it, if any."""

    state: SkillState
    level: Level | None = None
    target: Level | None = None
    step: int | None = None


@dataclass(frozen=True, slots=True)
class MapNode:
    """A graph skill with its mark and its children's nodes, by name."""

    skill: Skill
    mark: SkillMark
    children: tuple["MapNode", ...]

    def touched(self) -> bool:
        """Something in this tree is known, to learn or done."""
        return self.mark.state is not SkillState.NOT_NEEDED or any(
            child.touched() for child in self.children
        )


@dataclass(frozen=True, slots=True)
class SkillMap:
    """The marks, the graph as trees by root name (those with a skill known, to learn or
    done, and the `rest`), and the custom skills by id: outside the graph."""

    marks: dict[SkillKey, SkillMark]
    trees: tuple[MapNode, ...]
    rest: tuple[MapNode, ...]
    custom: tuple[tuple[CustomSkillRef, SkillMark], ...]

    @property
    def counts(self) -> dict[SkillState, int]:
        """How many skills, graph and custom, are in each state."""
        counts = Counter(mark.state for mark in self.marks.values())
        return {state: counts[state] for state in SkillState}


def skill_map(
    graph: SkillGraph, profile: Mapping[SkillKey, Level], steps: Iterable[MapStep] = ()
) -> SkillMap:
    """Every graph skill's mark, and the marks of the custom skills in the profile or the
    steps; without an active roadmap (no `steps`), only known and not needed."""
    marks: dict[SkillKey, SkillMark] = {
        skill.id: SkillMark(SkillState.NOT_NEEDED) for skill in graph
    }
    for skill, level in profile.items():
        marks[skill] = SkillMark(SkillState.KNOWN, level)
    # Done steps first, so a pending step on the same skill wins.
    for step in sorted(steps, key=lambda step: step.status is StepStatus.PENDING):
        state = SkillState.TO_LEARN if step.status is StepStatus.PENDING else SkillState.DONE
        marks[step.skill] = SkillMark(
            state, profile.get(step.skill), step.target_level, step.position
        )
    children: dict[int | None, list[Skill]] = {}
    for skill in sorted(graph, key=lambda skill: skill.name.casefold()):
        children.setdefault(skill.parent_id, []).append(skill)

    def node(skill: Skill) -> MapNode:
        return MapNode(skill, marks[skill.id], tuple(map(node, children.get(skill.id, []))))

    roots = [node(root) for root in children.get(None, [])]
    custom = sorted(
        (key for key in marks if isinstance(key, CustomSkillRef)), key=lambda key: key.id
    )
    return SkillMap(
        marks,
        trees=tuple(root for root in roots if root.touched()),
        rest=tuple(root for root in roots if not root.touched()),
        custom=tuple((key, marks[key]) for key in custom),
    )
