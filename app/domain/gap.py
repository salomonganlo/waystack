"""Planning core, gap rules: target skills + skill profile → gap. Pure: no I/O.

Every ancestor of a target skill joins as an implied skill at Beginner, unless the
targets already ask for it (then the target's level wins). A gap item exists when the
developer's current level is below the target level; no level counts as below Beginner.
"""

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from enum import StrEnum

from app.domain.profile import Level
from app.domain.skill_graph import SkillGraph


@dataclass(frozen=True, slots=True)
class TargetSkill:
    """A skill the goal requires, with its target level; lower priority comes earlier."""

    skill_id: int
    level: Level
    priority: int


class GapKind(StrEnum):
    MISSING = "missing"
    LEVEL_UP = "level up"


@dataclass(frozen=True, slots=True)
class GapItem:
    skill_id: int
    current_level: Level | None
    target_level: Level
    implied: bool
    priority: int

    @property
    def kind(self) -> GapKind:
        return GapKind.MISSING if self.current_level is None else GapKind.LEVEL_UP


@dataclass(frozen=True, slots=True)
class Gap:
    items: list[GapItem]
    covered: list[GapItem]


def compute_gap(
    targets: Iterable[TargetSkill], profile: Mapping[int, Level], graph: SkillGraph
) -> Gap:
    """Split the goal's skills into the gap and the "already covered" list.

    The order is deterministic: lower priority first, then parents before children,
    then skill id. An implied skill takes the earliest priority of the targets needing it.
    """
    targets = list(targets)
    explicit = {target.skill_id: target for target in targets}
    implied: dict[int, int] = {}  # skill id → priority
    for target in targets:
        for ancestor in graph.ancestors(target.skill_id):
            if ancestor.id not in explicit:
                implied[ancestor.id] = min(
                    implied.get(ancestor.id, target.priority), target.priority
                )

    wanted = [
        GapItem(skill_id, profile.get(skill_id), target.level, False, target.priority)
        for skill_id, target in explicit.items()
    ] + [
        GapItem(skill_id, profile.get(skill_id), Level.BEGINNER, True, priority)
        for skill_id, priority in implied.items()
    ]
    wanted.sort(
        key=lambda item: (item.priority, len(graph.ancestors(item.skill_id)), item.skill_id)
    )
    return Gap(
        items=[item for item in wanted if _below_target(item)],
        covered=[item for item in wanted if not _below_target(item)],
    )


def _below_target(item: GapItem) -> bool:
    """No level at all counts as below Beginner."""
    return item.current_level is None or item.current_level.rank < item.target_level.rank
