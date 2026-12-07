"""Planning core, gap rules: targets + skill profile + gap adjustments → gap. Pure: no I/O.

Every ancestor of a target skill joins as an implied skill at Beginner, unless the
targets already ask for it (then the target's level wins). A gap item exists when the
developer's current level is below the target level; no level counts as below Beginner.
Custom skills can be targets (added by a gap adjustment); they have no parents.
"""

from collections.abc import Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass
from enum import StrEnum
from typing import Self

from app.domain.profile import Level
from app.domain.skill_graph import Skill, SkillGraph


@dataclass(frozen=True, slots=True)
class CustomSkillRef:
    """A custom skill, by its stored id: outside the skill graph, so it has no parents."""

    id: int


type SkillKey = int | CustomSkillRef
"""A skill of the gap: a skill-graph id, or a custom skill."""


@dataclass(frozen=True, slots=True)
class TargetSkill:
    """A skill the goal requires, with its target level; lower priority comes earlier.

    Goal templates name graph skills; a goal interpreted by AI may name custom skills too.
    """

    skill_id: SkillKey
    level: Level
    priority: int


BASELINE_SKILL_NAME = "AI-assisted coding"
"""The one baseline skill: a custom skill every goal's targets include, at Beginner."""


def with_baseline(targets: Iterable[TargetSkill], baseline: SkillKey) -> list[TargetSkill]:
    """The goal's targets plus the baseline skill, last, at Beginner whatever the goal
    template or the AI asked for it. `compute_gap` keeps it there too: it ignores an
    exclusion of the baseline and caps an add of it."""
    others = [target for target in targets if target.skill_id != baseline]
    last = max((target.priority for target in others), default=0)
    return [*others, TargetSkill(baseline, Level.BEGINNER, last + 1)]


class GapKind(StrEnum):
    MISSING = "missing"
    LEVEL_UP = "level up"


@dataclass(frozen=True, slots=True)
class GapItem:
    skill: SkillKey
    current_level: Level | None
    target_level: Level
    implied: bool
    priority: int
    added: bool = False  # by a gap adjustment, not by the goal
    mandatory: bool = False  # always in the gap, and never above Beginner

    @property
    def kind(self) -> GapKind:
        return GapKind.MISSING if self.current_level is None else GapKind.LEVEL_UP


class AdjustmentKind(StrEnum):
    ADD = "add"
    EXCLUDE = "exclude"


@dataclass(frozen=True, slots=True)
class GapAdjustment:
    """A developer's own change to a roadmap's gap: add a skill at a level, or exclude one."""

    kind: AdjustmentKind
    skill: SkillKey
    level: Level | None = None

    @classmethod
    def exclude(cls, skill: SkillKey) -> Self:
        return cls(AdjustmentKind.EXCLUDE, skill)

    @classmethod
    def add(cls, skill: SkillKey, level: Level) -> Self:
        return cls(AdjustmentKind.ADD, skill, level)


@dataclass(frozen=True, slots=True)
class Gap:
    items: tuple[GapItem, ...]
    covered: tuple[GapItem, ...]
    excluded: tuple[SkillKey, ...] = ()
    restored: tuple[SkillKey, ...] = ()  # mandatory skills whose stored exclusion was ignored


def compute_gap(
    targets: Iterable[TargetSkill],
    profile: Mapping[SkillKey, Level],
    graph: SkillGraph,
    adjustments: Sequence[GapAdjustment] = (),
    mandatory: Collection[SkillKey] = (),
) -> Gap:
    """Split the goal's skills, after the developer's adjustments, into the gap and the
    "already covered" list.

    Adjustments apply in order: an add sets the skill's target level (a skill new to
    the goal comes after every goal target), an exclude removes the skill and the parents
    only it implied, and a later add cancels an exclude. A `mandatory` skill is the
    exception: an exclude of it is ignored (it is `restored`), and an add of it stays at
    Beginner.

    The order is deterministic: by priority, then parents before children, then graph
    skills by name, then custom skills by id. A skill's priority is the earliest among its
    own and those of the wanted skills built on it, so a parent never comes after its
    child.
    """
    wanted: dict[SkillKey, tuple[Level, int]] = {  # skill → (target level, priority)
        target.skill_id: (target.level, target.priority) for target in targets
    }
    added_priority = max((priority for _, priority in wanted.values()), default=0) + 1
    excluded: dict[SkillKey, None] = {}  # an ordered set
    added: dict[SkillKey, None] = {}  # skills new to the goal
    restored: dict[SkillKey, None] = {}
    for adjustment in adjustments:
        if adjustment.kind is AdjustmentKind.EXCLUDE:
            if adjustment.skill in mandatory:
                restored[adjustment.skill] = None
            else:
                excluded[adjustment.skill] = None
            continue
        excluded.pop(adjustment.skill, None)
        assert adjustment.level is not None  # an add always has its level
        level = Level.BEGINNER if adjustment.skill in mandatory else adjustment.level
        if adjustment.skill not in wanted:
            added[adjustment.skill] = None
        _, priority = wanted.get(adjustment.skill, (None, added_priority))
        wanted[adjustment.skill] = (level, priority)
    for skill in excluded:
        wanted.pop(skill, None)

    priorities: dict[SkillKey, int] = {skill: p for skill, (_, p) in wanted.items()}
    for skill, (_, priority) in wanted.items():
        for ancestor in _ancestors(graph, skill):
            if ancestor.id not in excluded:  # the others join as implied skills
                priorities[ancestor.id] = min(priorities.get(ancestor.id, priority), priority)

    items = [
        GapItem(
            skill,
            profile.get(skill),
            wanted[skill][0] if skill in wanted else Level.BEGINNER,
            implied=skill not in wanted,
            priority=priority,
            added=skill in added,
            mandatory=skill in mandatory,
        )
        for skill, priority in priorities.items()
    ]
    items.sort(key=lambda item: _order(graph, item))
    return Gap(
        items=tuple(item for item in items if _below_target(item)),
        covered=tuple(item for item in items if not _below_target(item)),
        excluded=tuple(excluded),
        restored=tuple(restored),
    )


def _ancestors(graph: SkillGraph, skill: SkillKey) -> list[Skill]:
    """A custom skill has no parents."""
    return [] if isinstance(skill, CustomSkillRef) else graph.ancestors(skill)


def _order(graph: SkillGraph, item: GapItem) -> tuple[int, int, bool, str, int]:
    """Priority, then depth (parents first), then graph skills by name, then custom skills
    in the order they were created (their names are not known here)."""
    match item.skill:
        case CustomSkillRef(id=custom_skill_id):
            return (item.priority, 0, True, "", custom_skill_id)
        case skill_id:
            name = graph[skill_id].name.casefold()
            return (item.priority, len(graph.ancestors(skill_id)), False, name, skill_id)


def _below_target(item: GapItem) -> bool:
    """No level at all counts as below Beginner."""
    return item.current_level is None or item.current_level.rank < item.target_level.rank
