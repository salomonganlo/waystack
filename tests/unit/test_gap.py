"""The planning core's gap rules: targets + skill profile → gap and "already covered"."""

import pytest

from app.domain.gap import GapItem, GapKind, TargetSkill, compute_gap
from app.domain.profile import Level
from app.domain.skill_graph import SkillGraph

JAVASCRIPT, NODE, NEXT, PYTHON, FASTAPI = 7, 33, 113, 75, 430

# Children listed before their parents, as the real skills.json may do.
GRAPH = SkillGraph.from_records(
    [
        {"id": NEXT, "name": "Next.js", "parent_id": NODE},
        {"id": NODE, "name": "Node.js", "parent_id": JAVASCRIPT},
        {"id": JAVASCRIPT, "name": "JavaScript", "parent_id": None},
        {"id": FASTAPI, "name": "FastAPI", "parent_id": PYTHON},
        {"id": PYTHON, "name": "Python", "parent_id": None},
    ]
)


def target(skill_id: int, level: Level = Level.INTERMEDIATE, priority: int = 1) -> TargetSkill:
    return TargetSkill(skill_id=skill_id, level=level, priority=priority)


def by_skill(items: tuple[GapItem, ...]) -> dict[int, GapItem]:
    return {item.skill_id: item for item in items}


def test_implied_parents_are_added_at_beginner() -> None:
    gap = compute_gap([target(FASTAPI, Level.ADVANCED)], {}, GRAPH)

    items = by_skill(gap.items)
    assert set(items) == {FASTAPI, PYTHON}
    assert items[PYTHON].target_level is Level.BEGINNER
    assert items[PYTHON].implied
    assert not items[FASTAPI].implied
    assert items[FASTAPI].target_level is Level.ADVANCED


@pytest.mark.parametrize("parent_first", [True, False], ids=["parent-first", "child-first"])
def test_a_template_level_wins_over_the_implied_beginner(parent_first: bool) -> None:
    targets = [target(PYTHON, Level.ADVANCED), target(FASTAPI, Level.INTERMEDIATE)]

    gap = compute_gap(targets if parent_first else targets[::-1], {}, GRAPH)

    python = by_skill(gap.items)[PYTHON]
    assert python.target_level is Level.ADVANCED
    assert not python.implied


def test_a_depth_3_chain_is_fully_expanded() -> None:
    gap = compute_gap([target(NEXT)], {}, GRAPH)

    items = by_skill(gap.items)
    assert set(items) == {NEXT, NODE, JAVASCRIPT}
    assert [items[skill].implied for skill in (NODE, JAVASCRIPT)] == [True, True]
    assert {items[skill].target_level for skill in (NODE, JAVASCRIPT)} == {Level.BEGINNER}


@pytest.mark.parametrize("current", [Level.INTERMEDIATE, Level.EXPERT], ids=["at", "above"])
def test_a_skill_at_or_above_its_target_is_already_covered_not_in_the_gap(
    current: Level,
) -> None:
    gap = compute_gap([target(PYTHON, Level.INTERMEDIATE)], {PYTHON: current}, GRAPH)

    assert gap.items == ()
    assert [(item.skill_id, item.current_level) for item in gap.covered] == [(PYTHON, current)]


def test_a_skill_below_its_target_is_level_up_and_an_absent_one_is_missing() -> None:
    gap = compute_gap(
        [target(FASTAPI, Level.ADVANCED), target(PYTHON, Level.ADVANCED)],
        {PYTHON: Level.BEGINNER},
        GRAPH,
    )

    items = by_skill(gap.items)
    assert items[PYTHON].kind is GapKind.LEVEL_UP
    assert items[PYTHON].current_level is Level.BEGINNER
    assert items[FASTAPI].kind is GapKind.MISSING
    assert items[FASTAPI].current_level is None


def test_the_gap_is_deterministic_whatever_the_order_of_the_targets() -> None:
    targets = [target(NEXT, priority=2), target(FASTAPI, priority=1)]

    gaps = [compute_gap(order, {}, GRAPH) for order in (targets, targets[::-1], targets)]

    assert gaps[0] == gaps[1] == gaps[2]
    # Lower priority first; within one priority, parents before children.
    assert [item.skill_id for item in gaps[0].items] == [PYTHON, FASTAPI, JAVASCRIPT, NODE, NEXT]
