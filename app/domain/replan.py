"""Planning core, re-plan rules: previous path version + new plan → next version + diff.

Pure: no I/O. Done steps come first, in their previous order, then the planned steps
still to do, in the gap's order.
"""

from collections.abc import Mapping, Sequence, Set
from dataclasses import dataclass, replace
from enum import StrEnum

from app.domain.gap import CustomSkillRef, Gap, GapItem, SkillKey
from app.domain.path import PlannedStep, StepStatus
from app.domain.product_needs import NeedsShift
from app.domain.profile import Level
from app.domain.skill_graph import SkillGraph


class ChangeKind(StrEnum):
    KEPT = "kept"
    ADDED = "added"
    DROPPED = "dropped"


class ChangeReason(StrEnum):
    COMPLETED = "completed"
    STILL_NEEDED = "still needed for your goal"
    ADDED_BY_YOU = "added by you"
    IMPLIED = "new implied skill for"  # followed by the child skill's name
    NEEDED = "needed for your goal"
    EXCLUDED = "excluded by you"
    AT_TARGET = "already at target level in your profile"
    NOT_IN_GOAL = "no longer in your goal"
    MARKET = "market demand changed"
    NEEDS = "product needs changed"
    DESCRIPTION = "project description changed"  # its product needs were ranked again
    MANDATORY = "always part of the path"  # a stored exclusion of a mandatory skill is ignored


@dataclass(frozen=True, slots=True)
class StepChange:
    """One line of a path diff: what happened to a step's skill, and why.

    `implied_for` names the child skill of a new implied skill.
    """

    skill: SkillKey
    target_level: Level
    kind: ChangeKind
    reason: ChangeReason
    implied_for: int | None = None
    # For a MARKET change: the share of posts naming the skill before (None: no earlier
    # snapshot) and after a market refresh, in whole percent.
    before_percent: int | None = None
    after_percent: int | None = None
    # For a NEEDS or DESCRIPTION change: the skill's rank in the product needs before and
    # after a refresh (None: not ranked).
    before_rank: int | None = None
    after_rank: int | None = None


@dataclass(frozen=True, slots=True)
class MarketShift:
    """A skill's share of the market snapshot's posts before and after a refresh."""

    before: int | None
    after: int


@dataclass(frozen=True, slots=True)
class VersionStep:
    """A step of a path version, with its status."""

    planned: PlannedStep
    status: StepStatus = StepStatus.PENDING

    @property
    def is_done(self) -> bool:
        return self.status is not StepStatus.PENDING


@dataclass(frozen=True, slots=True)
class Replan:
    """The steps of the next path version, and its path diff from the previous one."""

    steps: tuple[VersionStep, ...]
    changes: tuple[StepChange, ...]


def replan(
    previous: Sequence[VersionStep],
    planned: Sequence[PlannedStep],
    gap: Gap,
    graph: SkillGraph,
    *,
    done: Mapping[int, StepStatus] | None = None,
    market: Mapping[SkillKey, MarketShift] | None = None,
    needs: Mapping[SkillKey, NeedsShift] | None = None,
    needs_reason: ChangeReason = ChangeReason.NEEDS,
) -> Replan | None:
    """The next path version after `previous`, whose steps at the positions in `done`
    are done now; None when it would be identical to `previous`. A pending step kept
    across a market refresh (`market`: each skill's shift) or a product needs refresh
    (`needs`, for `needs_reason`) says so in its reason.

    A done step is kept while its skill is in the goal (in the gap or covered); a
    pending step while its skill is in the gap. The planned steps a kept done step
    already covers are left out.
    """
    done = done or {}
    marked = [
        replace(step, status=done.get(step.planned.position, step.status)) for step in previous
    ]
    in_goal = {item.skill for item in (*gap.items, *gap.covered)}
    kept_done = [step for step in marked if step.is_done and step.planned.skill in in_goal]
    to_do = [step for step in planned if not any(_covers(d, step) for d in kept_done)]
    steps = tuple(
        replace(step, planned=replace(step.planned, position=position))
        for position, step in enumerate([*kept_done, *map(VersionStep, to_do)], start=1)
    )
    if [(s.planned.shape, s.status) for s in steps] == [
        (s.planned.shape, s.status) for s in previous
    ]:
        return None

    pending_before = {step.planned.skill for step in marked if not step.is_done}
    items = {item.skill: item for item in gap.items}
    shifts = _Shifts(market or {}, needs or {}, needs_reason)
    changes = [_kept_or_added(step, pending_before, items, gap, graph, shifts) for step in steps]
    kept_positions = {step.planned.position for step in kept_done}
    to_do_skills = {step.skill for step in to_do}
    changes += [
        _change(step.planned, ChangeKind.DROPPED, _dropped_because(step.planned.skill, gap))
        for step in marked
        if not _carried(step, kept_positions, to_do_skills)
    ]
    return Replan(steps, tuple(changes))


@dataclass(frozen=True, slots=True)
class _Shifts:
    """How a refresh moved each skill: market shares, or product needs ranks."""

    market: Mapping[SkillKey, MarketShift]
    needs: Mapping[SkillKey, NeedsShift]
    needs_reason: ChangeReason


def _kept_or_added(
    step: VersionStep,
    pending_before: Set[SkillKey],
    items: Mapping[SkillKey, GapItem],
    gap: Gap,
    graph: SkillGraph,
    shifts: _Shifts,
) -> StepChange:
    """A step of the new version: a done step kept, a pending one kept, or a new one."""
    if step.is_done:
        return _change(step.planned, ChangeKind.KEPT, ChangeReason.COMPLETED)
    if step.planned.skill in pending_before:
        if shift := shifts.market.get(step.planned.skill):
            return replace(
                _change(step.planned, ChangeKind.KEPT, ChangeReason.MARKET),
                before_percent=shift.before,
                after_percent=shift.after,
            )
        if moved := shifts.needs.get(step.planned.skill):
            return replace(
                _change(step.planned, ChangeKind.KEPT, shifts.needs_reason),
                before_rank=moved.before,
                after_rank=moved.after,
            )
        return _change(step.planned, ChangeKind.KEPT, ChangeReason.STILL_NEEDED)
    return _added(step.planned, gap, items[step.planned.skill], graph)


def _carried(step: VersionStep, kept_positions: Set[int], to_do_skills: Set[SkillKey]) -> bool:
    """A previous step lives on in the new version: as itself when done (by its previous
    position), as the planned step for its skill when pending."""
    if step.is_done:
        return step.planned.position in kept_positions
    return step.planned.skill in to_do_skills


def _covers(done: VersionStep, step: PlannedStep) -> bool:
    """The done step already reached the planned step's skill and target level."""
    return (
        done.planned.skill == step.skill
        and done.planned.target_level.rank >= step.target_level.rank
    )


def _change(
    step: PlannedStep, kind: ChangeKind, reason: ChangeReason, implied_for: int | None = None
) -> StepChange:
    return StepChange(step.skill, step.target_level, kind, reason, implied_for)


def _added(step: PlannedStep, gap: Gap, item: GapItem, graph: SkillGraph) -> StepChange:
    """A new step: added by the developer, implied by a child in the gap, or needed."""
    if item.skill in gap.restored:
        return _change(step, ChangeKind.ADDED, ChangeReason.MANDATORY)
    if item.added:
        return _change(step, ChangeKind.ADDED, ChangeReason.ADDED_BY_YOU)
    if item.implied:
        child = _child_in_gap(item.skill, gap, graph)
        return _change(step, ChangeKind.ADDED, ChangeReason.IMPLIED, child)
    return _change(step, ChangeKind.ADDED, ChangeReason.NEEDED)


def _child_in_gap(skill: SkillKey, gap: Gap, graph: SkillGraph) -> int | None:
    """The first skill of the gap built on `skill` (its nearest one, parents come first)."""
    return next(
        (
            item.skill
            for item in gap.items
            if not isinstance(item.skill, CustomSkillRef)
            and any(ancestor.id == skill for ancestor in graph.ancestors(item.skill))
        ),
        None,
    )


def _dropped_because(skill: SkillKey, gap: Gap) -> ChangeReason:
    if skill in gap.excluded:
        return ChangeReason.EXCLUDED
    if any(item.skill == skill for item in gap.covered):
        return ChangeReason.AT_TARGET
    return ChangeReason.NOT_IN_GOAL
