"""The skill map: each skill's state against the profile and the active roadmap's steps."""

from collections.abc import Sequence
from dataclasses import dataclass

import pytest

from app.domain.gap import CustomSkillRef, SkillKey
from app.domain.path import StepStatus
from app.domain.profile import Level
from app.domain.skill_graph import Skill, SkillGraph
from app.domain.skill_map import MapNode, SkillMark, SkillState, skill_map

JS, NODE, NEXT, PY, GO = 1, 2, 3, 4, 5
# Next.js is listed before its parent Node.js, which comes before its own parent JavaScript.
GRAPH = SkillGraph(
    [
        Skill(NEXT, "Next.js", NODE),
        Skill(NODE, "Node.js", JS),
        Skill(JS, "JavaScript", None),
        Skill(PY, "Python", None),
        Skill(GO, "Go", None),
    ]
)


def test_without_a_roadmap_a_profile_skill_is_known_and_the_others_not_needed() -> None:
    found = skill_map(GRAPH, {NODE: Level.ADVANCED})

    assert found.marks[NODE].state is SkillState.KNOWN
    assert found.marks[NODE].level is Level.ADVANCED
    assert {found.marks[skill].state for skill in (JS, NEXT, PY, GO)} == {SkillState.NOT_NEEDED}


@dataclass(frozen=True)
class FakeStep:
    skill: SkillKey
    position: int
    target_level: Level
    status: StepStatus = StepStatus.PENDING


def test_a_pending_step_is_to_learn_with_its_target_and_step_even_on_a_known_skill() -> None:
    steps = [FakeStep(NODE, 1, Level.ADVANCED), FakeStep(NEXT, 2, Level.BEGINNER)]

    found = skill_map(GRAPH, {NODE: Level.BEGINNER}, steps)

    assert found.marks[NODE] == SkillMark(SkillState.TO_LEARN, Level.BEGINNER, Level.ADVANCED, 1)
    assert found.marks[NEXT] == SkillMark(SkillState.TO_LEARN, None, Level.BEGINNER, 2)


@pytest.mark.parametrize("status", [StepStatus.DONE, StepStatus.DONE_SELF_REPORTED])
def test_a_done_step_is_done_whatever_the_profile_says(status: StepStatus) -> None:
    steps = [FakeStep(PY, 1, Level.INTERMEDIATE, status)]

    found = skill_map(GRAPH, {PY: Level.INTERMEDIATE}, steps)

    assert found.marks[PY] == SkillMark(SkillState.DONE, Level.INTERMEDIATE, Level.INTERMEDIATE, 1)


def names(trees: Sequence[MapNode]) -> list[object]:
    """Each tree as its root name, followed by its children's trees when it has any."""
    return [
        [node.skill.name, *names(node.children)] if node.children else node.skill.name
        for node in trees
    ]


def test_trees_nest_children_under_a_parent_listed_after_them_and_fold_the_untouched() -> None:
    found = skill_map(GRAPH, {NEXT: Level.BEGINNER}, [FakeStep(GO, 1, Level.BEGINNER)])

    assert names(found.trees) == ["Go", ["JavaScript", ["Node.js", "Next.js"]]]
    assert names(found.rest) == ["Python"]


RUST, BASELINE = CustomSkillRef(7), CustomSkillRef(3)


def test_custom_skills_of_the_profile_and_the_steps_are_outside_the_graph_in_id_order() -> None:
    found = skill_map(GRAPH, {RUST: Level.EXPERT}, [FakeStep(BASELINE, 1, Level.BEGINNER)])

    assert found.custom == (
        (BASELINE, SkillMark(SkillState.TO_LEARN, None, Level.BEGINNER, 1)),
        (RUST, SkillMark(SkillState.KNOWN, Level.EXPERT)),
    )
    assert all(isinstance(node.skill.id, int) for node in found.trees + found.rest)


def test_counts_cover_graph_and_custom_skills_by_state() -> None:
    profile = {PY: Level.ADVANCED, RUST: Level.EXPERT, NODE: Level.BEGINNER, GO: Level.BEGINNER}
    steps = [
        FakeStep(GO, 1, Level.BEGINNER, StepStatus.DONE),
        FakeStep(NODE, 2, Level.INTERMEDIATE),
        FakeStep(BASELINE, 3, Level.BEGINNER),
    ]

    found = skill_map(GRAPH, profile, steps)

    assert found.counts == {
        SkillState.KNOWN: 2,  # Python, Rust
        SkillState.TO_LEARN: 2,  # Node.js, the baseline
        SkillState.DONE: 1,  # Go
        SkillState.NOT_NEEDED: 2,  # JavaScript, Next.js
    }


def test_a_pending_step_wins_over_a_done_step_on_the_same_skill() -> None:
    steps = [FakeStep(GO, 2, Level.ADVANCED), FakeStep(GO, 1, Level.BEGINNER, StepStatus.DONE)]

    assert skill_map(GRAPH, {GO: Level.BEGINNER}, steps).marks[GO].state is SkillState.TO_LEARN
