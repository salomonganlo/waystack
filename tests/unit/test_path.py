"""The planning core's path rules: gap → ordered steps, each with its texts and estimate."""

import pytest

from app.domain.gap import CustomSkillRef, GapAdjustment, SkillKey, TargetSkill, compute_gap
from app.domain.path import PlannedStep, estimate_hours, plan_path, weeks_for
from app.domain.profile import Level
from app.domain.resources import Resource
from app.domain.skill_graph import SkillGraph

JAVASCRIPT, NODE, NEXT, PYTHON, FASTAPI, DJANGO, GIT = 7, 33, 113, 75, 430, 57, 233
RUST, ELIXIR = CustomSkillRef(1), CustomSkillRef(2)
CUSTOM_NAMES = {RUST: "Rust", ELIXIR: "Elixir"}

# Children listed before their parents, as the real skills.json may do.
GRAPH = SkillGraph.from_records(
    [
        {"id": NEXT, "name": "Next.js", "parent_id": NODE},
        {"id": NODE, "name": "Node.js", "parent_id": JAVASCRIPT},
        {"id": JAVASCRIPT, "name": "JavaScript", "parent_id": None},
        {"id": FASTAPI, "name": "FastAPI", "parent_id": PYTHON},
        {"id": DJANGO, "name": "Django", "parent_id": PYTHON},
        {"id": PYTHON, "name": "Python", "parent_id": None},
        {"id": GIT, "name": "Git", "parent_id": None},
    ]
)


def target(skill_id: int, level: Level = Level.INTERMEDIATE, priority: int = 1) -> TargetSkill:
    return TargetSkill(skill_id=skill_id, level=level, priority=priority)


def order(
    targets: list[TargetSkill], adjustments: list[GapAdjustment] | None = None
) -> list[SkillKey]:
    gap = compute_gap(targets, {}, GRAPH, adjustments or [])
    return [step.skill for step in plan_path(gap, GRAPH, CUSTOM_NAMES, hours_per_week=5)]


def test_one_step_per_gap_item_with_every_ancestor_before_its_descendants() -> None:
    steps = order([target(NEXT, priority=1), target(NODE, Level.ADVANCED, priority=3)])

    assert steps == [JAVASCRIPT, NODE, NEXT]


def test_template_priority_orders_skills_that_do_not_depend_on_each_other() -> None:
    steps = order([target(GIT, priority=3), target(NEXT, priority=2), target(DJANGO, priority=1)])

    assert steps == [PYTHON, DJANGO, JAVASCRIPT, NODE, NEXT, GIT]


def test_skills_the_developer_added_come_after_the_template_skills() -> None:
    added = [GapAdjustment.add(RUST, Level.BEGINNER), GapAdjustment.add(GIT, Level.BEGINNER)]

    steps = order([target(FASTAPI, priority=2), target(DJANGO, priority=5)], added)

    assert steps == [PYTHON, FASTAPI, DJANGO, GIT, RUST]


def test_skill_name_breaks_the_remaining_ties() -> None:
    # Same priority, same depth: Django before FastAPI, Git before Python, by name.
    steps = order([target(FASTAPI), target(DJANGO), target(PYTHON), target(GIT)])

    assert steps == [GIT, PYTHON, DJANGO, FASTAPI]


def test_the_same_input_always_gives_the_same_order() -> None:
    targets = [target(NEXT, priority=2), target(GIT, priority=2), target(FASTAPI, priority=1)]
    added = [GapAdjustment.add(ELIXIR, Level.BEGINNER), GapAdjustment.add(RUST, Level.BEGINNER)]

    # Custom skills: the pure core knows only their ids, so the first created comes first.
    orders = [order(t, added) for t in (targets, targets[::-1], targets[1:] + targets[:1])]

    assert orders[0] == orders[1] == orders[2]
    assert orders[0] == [PYTHON, FASTAPI, GIT, JAVASCRIPT, NODE, NEXT, RUST, ELIXIR]


# Time estimates: hours per level step, summed from the current level to the target.


@pytest.mark.parametrize(
    ("target_level", "hours"),
    [(Level.BEGINNER, 10), (Level.INTERMEDIATE, 30), (Level.ADVANCED, 70), (Level.EXPERT, 130)],
)
def test_a_missing_skill_counts_every_level_up_to_the_target(
    target_level: Level, hours: int
) -> None:
    assert estimate_hours(None, target_level) == hours


@pytest.mark.parametrize(
    ("current", "target_level", "hours"),
    [
        (Level.BEGINNER, Level.INTERMEDIATE, 20),
        (Level.BEGINNER, Level.EXPERT, 120),
        (Level.INTERMEDIATE, Level.ADVANCED, 40),
        (Level.ADVANCED, Level.EXPERT, 60),
    ],
)
def test_a_level_up_counts_only_the_remaining_levels(
    current: Level, target_level: Level, hours: int
) -> None:
    assert estimate_hours(current, target_level) == hours


@pytest.mark.parametrize(
    ("hours", "hours_per_week", "weeks"), [(30, 5, 6), (31, 5, 7), (10, 60, 1), (130, 7, 19)]
)
def test_weeks_are_rounded_up(hours: int, hours_per_week: int, weeks: int) -> None:
    assert weeks_for(hours, hours_per_week) == weeks


# Step texts: template text per level, and a "why now" from the ordering reason.


def plan(
    targets: list[TargetSkill],
    adjustments: list[GapAdjustment] | None = None,
    profile: dict[SkillKey, Level] | None = None,
) -> dict[SkillKey, PlannedStep]:
    gap = compute_gap(targets, profile or {}, GRAPH, adjustments or [])
    return {step.skill: step for step in plan_path(gap, GRAPH, CUSTOM_NAMES, hours_per_week=4)}


def test_a_step_has_its_position_texts_resources_and_estimate() -> None:
    steps = plan([target(NEXT, Level.ADVANCED)], profile={NODE: Level.BEGINNER})

    assert list(steps) == [JAVASCRIPT, NEXT]  # Node.js at Beginner is covered: no step
    assert steps[NEXT] == PlannedStep(
        skill=NEXT,
        position=2,
        current_level=None,
        target_level=Level.ADVANCED,
        objective=(
            "Build and explain Next.js features at Advanced level: design choices,"
            " trade-offs and debugging."
        ),
        checkpoint=(
            "Build a small project that uses Next.js to handle a realistic edge case,"
            " and document the trade-offs. AI help is allowed."
        ),
        why_now="Highest priority for your goal",
        resources=(Resource("Next.js official documentation", "https://nextjs.org/docs"),),
        hours=70,  # 10 + 20 + 40
        weeks=18,  # at 4 hours a week, rounded up
    )
    assert steps[JAVASCRIPT].position == 1
    assert steps[JAVASCRIPT].why_now == "Needed before Next.js"


def test_why_now_follows_the_ordering_reason() -> None:
    steps = plan(
        [target(FASTAPI, priority=1), target(GIT, priority=2)],
        [GapAdjustment.add(RUST, Level.BEGINNER)],
        profile={GIT: Level.BEGINNER},
    )

    assert {skill: step.why_now for skill, step in steps.items()} == {
        PYTHON: "Needed before FastAPI",
        FASTAPI: "Highest priority for your goal",
        GIT: "Next by priority for your goal",
        RUST: "Added by you",
    }
    assert steps[GIT].objective.startswith("Build and explain Git features at Intermediate")
    assert steps[GIT].hours == 20  # Beginner → Intermediate only
    assert steps[RUST].checkpoint == (
        "Build a small project that uses Rust to solve one simple task, and explain each part."
        " AI help is allowed."
    )
    assert steps[RUST].resources[0].title == "Search: Rust documentation"
