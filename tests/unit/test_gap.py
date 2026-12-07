"""The planning core's gap rules: targets + skill profile → gap and "already covered"."""

import pytest

from app.domain.gap import (
    CustomSkillRef,
    Gap,
    GapAdjustment,
    GapItem,
    GapKind,
    SkillKey,
    TargetSkill,
    compute_gap,
    with_baseline,
)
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


def by_skill(items: tuple[GapItem, ...]) -> dict[SkillKey, GapItem]:
    return {item.skill: item for item in items}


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
    assert [(item.skill, item.current_level) for item in gap.covered] == [(PYTHON, current)]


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
    assert [item.skill for item in gaps[0].items] == [PYTHON, FASTAPI, JAVASCRIPT, NODE, NEXT]


# Gap adjustments: the developer's own changes, applied in creation order.


def test_excluding_a_gap_item_removes_it_and_lists_it_as_excluded() -> None:
    gap = compute_gap([target(FASTAPI)], {}, GRAPH, [GapAdjustment.exclude(FASTAPI)])

    assert FASTAPI not in by_skill(gap.items)
    assert gap.excluded == (FASTAPI,)


def test_excluding_an_implied_parent_removes_only_that_parent() -> None:
    gap = compute_gap([target(NEXT)], {}, GRAPH, [GapAdjustment.exclude(NODE)])

    assert set(by_skill(gap.items)) == {NEXT, JAVASCRIPT}


def test_adding_a_graph_skill_brings_its_implied_parents_at_beginner() -> None:
    gap = compute_gap([target(FASTAPI)], {}, GRAPH, [GapAdjustment.add(NEXT, Level.ADVANCED)])

    items = by_skill(gap.items)
    assert set(items) == {FASTAPI, PYTHON, NEXT, NODE, JAVASCRIPT}
    assert (items[NEXT].target_level, items[NEXT].implied) == (Level.ADVANCED, False)
    assert {items[skill].target_level for skill in (NODE, JAVASCRIPT)} == {Level.BEGINNER}
    assert [item.skill for item in gap.items][-3:] == [JAVASCRIPT, NODE, NEXT]  # added last


def test_excluding_a_target_drops_the_parents_only_it_implied() -> None:
    targets = [target(NEXT), target(FASTAPI)]

    gap = compute_gap(targets, {}, GRAPH, [GapAdjustment.exclude(NEXT)])

    assert set(by_skill(gap.items)) == {FASTAPI, PYTHON}


RUST = CustomSkillRef(1)


def test_adding_a_custom_skill_adds_it_alone_since_it_has_no_parents() -> None:
    gap = compute_gap([target(PYTHON)], {}, GRAPH, [GapAdjustment.add(RUST, Level.BEGINNER)])

    items = by_skill(gap.items)
    assert set(items) == {PYTHON, RUST}
    assert (items[RUST].kind, items[RUST].target_level) == (GapKind.MISSING, Level.BEGINNER)


@pytest.mark.parametrize("current", [Level.BEGINNER, Level.EXPERT], ids=["at", "above"])
def test_adding_a_skill_already_at_or_above_its_level_makes_no_gap_item(current: Level) -> None:
    adjustments = [GapAdjustment.add(RUST, Level.BEGINNER)]

    gap = compute_gap([], {RUST: current}, GRAPH, adjustments)

    assert gap.items == ()
    assert [(item.skill, item.current_level) for item in gap.covered] == [(RUST, current)]


def test_re_adding_an_excluded_skill_cancels_the_exclusion() -> None:
    adjustments = [GapAdjustment.exclude(FASTAPI), GapAdjustment.add(FASTAPI, Level.EXPERT)]

    gap = compute_gap([target(FASTAPI)], {}, GRAPH, adjustments)

    assert by_skill(gap.items)[FASTAPI].target_level is Level.EXPERT
    assert gap.excluded == ()


def test_an_exclusion_after_an_add_wins() -> None:
    adjustments = [GapAdjustment.add(NEXT, Level.EXPERT), GapAdjustment.exclude(NEXT)]

    gap = compute_gap([target(PYTHON)], {}, GRAPH, adjustments)

    assert set(by_skill(gap.items)) == {PYTHON}
    assert gap.excluded == (NEXT,)


def test_undoing_the_last_adjustment_restores_the_previous_gap() -> None:
    targets = [target(NEXT), target(FASTAPI, Level.ADVANCED)]
    profile: dict[SkillKey, Level] = {PYTHON: Level.BEGINNER}
    before = [GapAdjustment.exclude(NODE), GapAdjustment.add(RUST, Level.INTERMEDIATE)]

    with_last = compute_gap(targets, profile, GRAPH, [*before, GapAdjustment.exclude(FASTAPI)])
    undone = compute_gap(targets, profile, GRAPH, before)

    assert FASTAPI not in by_skill(with_last.items)
    assert undone == Gap(
        items=(
            GapItem(JAVASCRIPT, None, Level.BEGINNER, implied=True, priority=1),
            GapItem(FASTAPI, None, Level.ADVANCED, implied=False, priority=1),
            GapItem(NEXT, None, Level.INTERMEDIATE, implied=False, priority=1),
            GapItem(RUST, None, Level.INTERMEDIATE, implied=False, priority=2, added=True),
        ),
        covered=(GapItem(PYTHON, Level.BEGINNER, Level.BEGINNER, implied=True, priority=1),),
        excluded=(NODE,),
    )


def test_an_added_parent_of_a_goal_target_still_comes_before_it() -> None:
    gap = compute_gap([target(NEXT)], {}, GRAPH, [GapAdjustment.add(NODE, Level.ADVANCED)])

    assert [item.skill for item in gap.items] == [JAVASCRIPT, NODE, NEXT]
    assert by_skill(gap.items)[NODE].target_level is Level.ADVANCED


def test_a_re_added_target_keeps_its_place_before_its_children() -> None:
    targets = [target(PYTHON), target(FASTAPI)]
    adjustments = [GapAdjustment.exclude(PYTHON), GapAdjustment.add(PYTHON, Level.ADVANCED)]

    gap = compute_gap(targets, {}, GRAPH, adjustments)

    assert [item.skill for item in gap.items] == [PYTHON, FASTAPI]


def test_a_parent_target_comes_before_a_child_target_with_a_lower_priority() -> None:
    targets = [target(NEXT, priority=1), target(NODE, Level.ADVANCED, priority=3)]

    gap = compute_gap([*targets, target(FASTAPI, priority=2)], {}, GRAPH)

    assert [item.skill for item in gap.items] == [JAVASCRIPT, NODE, NEXT, PYTHON, FASTAPI]


BASELINE = CustomSkillRef(9)


def test_with_baseline_adds_the_skill_last_at_beginner() -> None:
    targets = [TargetSkill(PYTHON, Level.ADVANCED, 1), TargetSkill(FASTAPI, Level.BEGINNER, 2)]

    assert with_baseline(targets, BASELINE) == [
        *targets,
        TargetSkill(BASELINE, Level.BEGINNER, 3),
    ]


def test_with_baseline_caps_a_target_that_already_names_it_at_beginner() -> None:
    targets = [TargetSkill(BASELINE, Level.EXPERT, 1), TargetSkill(PYTHON, Level.BEGINNER, 2)]

    assert with_baseline(targets, BASELINE) == [
        TargetSkill(PYTHON, Level.BEGINNER, 2),
        TargetSkill(BASELINE, Level.BEGINNER, 3),
    ]
