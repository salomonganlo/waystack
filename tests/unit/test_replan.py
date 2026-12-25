"""The planning core's re-plan rules: previous path version + new gap → next version and
its path diff (kept / added / dropped, each with its reason)."""

from collections.abc import Mapping, Sequence
from dataclasses import replace

from app.domain.gap import GapAdjustment, SkillKey, TargetSkill, compute_gap
from app.domain.path import StepStatus, plan_path
from app.domain.profile import Level
from app.domain.replan import (
    ChangeKind,
    ChangeReason,
    Replan,
    VersionStep,
    path_length,
    replan,
)
from app.domain.resources import Resource
from app.domain.skill_graph import SkillGraph

JAVASCRIPT, NODE, NEXT, PYTHON, FASTAPI, GIT, DOCKER = 7, 33, 113, 75, 430, 233, 13

GRAPH = SkillGraph.from_records(
    [
        {"id": NEXT, "name": "Next.js", "parent_id": NODE},
        {"id": NODE, "name": "Node.js", "parent_id": JAVASCRIPT},
        {"id": JAVASCRIPT, "name": "JavaScript", "parent_id": None},
        {"id": FASTAPI, "name": "FastAPI", "parent_id": PYTHON},
        {"id": PYTHON, "name": "Python", "parent_id": None},
        {"id": GIT, "name": "Git", "parent_id": None},
        {"id": DOCKER, "name": "Docker", "parent_id": None},
    ]
)

TARGETS = [
    TargetSkill(GIT, Level.INTERMEDIATE, 1),
    TargetSkill(FASTAPI, Level.INTERMEDIATE, 2),
    TargetSkill(DOCKER, Level.BEGINNER, 3),
]
"""Gap with an empty profile: Git, Python (implied by FastAPI), FastAPI, Docker."""


def plan(
    profile: Mapping[SkillKey, Level] | None = None,
    adjustments: Sequence[GapAdjustment] = (),
    previous: Sequence[VersionStep] = (),
    done: Mapping[int, StepStatus] | None = None,
) -> Replan | None:
    """Re-plan `previous` against the gap of `TARGETS` for this profile and adjustments."""
    gap = compute_gap(TARGETS, profile or {}, GRAPH, adjustments)
    planned = plan_path(gap, GRAPH, {}, hours_per_week=5)
    return replan(previous, planned, gap, GRAPH, done=done)


def version_1() -> tuple[VersionStep, ...]:
    first = plan()
    assert first is not None
    return first.steps


def skills(result: Replan | None) -> list[SkillKey]:
    assert result is not None
    return [step.planned.skill for step in result.steps]


def changes(result: Replan | None) -> dict[SkillKey, tuple[ChangeKind, ChangeReason]]:
    assert result is not None
    return {change.skill: (change.kind, change.reason) for change in result.changes}


KEPT = (ChangeKind.KEPT, ChangeReason.STILL_NEEDED)


def test_an_identical_plan_makes_no_new_version() -> None:
    assert plan(previous=version_1()) is None


def test_steps_whose_text_or_resources_were_enriched_make_no_new_version() -> None:
    written = Resource("A found tutorial", "https://tutorials.example.com/git")
    enriched = tuple(
        replace(
            step,
            planned=replace(
                step.planned,
                objective="AI objective",
                checkpoint="AI checkpoint",
                why_now="AI why now",
                resources=(written,),
            ),
        )
        for step in version_1()
    )

    assert plan(previous=enriched) is None


def test_an_excluded_pending_step_is_dropped_and_the_others_are_kept() -> None:
    result = plan(adjustments=[GapAdjustment.exclude(DOCKER)], previous=version_1())

    assert skills(result) == [GIT, PYTHON, FASTAPI]
    assert changes(result) == {
        GIT: KEPT,
        PYTHON: KEPT,
        FASTAPI: KEPT,
        DOCKER: (ChangeKind.DROPPED, ChangeReason.EXCLUDED),
    }


def test_a_pending_step_whose_skill_reached_its_target_in_the_profile_is_dropped() -> None:
    result = plan(profile={DOCKER: Level.ADVANCED}, previous=version_1())

    assert changes(result)[DOCKER] == (ChangeKind.DROPPED, ChangeReason.AT_TARGET)


def test_a_skill_the_developer_added_comes_with_its_new_implied_parents() -> None:
    result = plan(adjustments=[GapAdjustment.add(NEXT, Level.BEGINNER)], previous=version_1())

    assert skills(result) == [GIT, PYTHON, FASTAPI, DOCKER, JAVASCRIPT, NODE, NEXT]
    assert result is not None
    added = {c.skill: (c.reason, c.implied_for) for c in result.changes if c.kind == "added"}
    assert added == {
        JAVASCRIPT: (ChangeReason.IMPLIED, NODE),
        NODE: (ChangeReason.IMPLIED, NEXT),
        NEXT: (ChangeReason.ADDED_BY_YOU, None),
    }


def test_undoing_an_added_skill_drops_its_steps_as_no_longer_in_the_goal() -> None:
    added = plan(adjustments=[GapAdjustment.add(NEXT, Level.BEGINNER)], previous=version_1())
    assert added is not None

    result = plan(previous=added.steps)

    assert skills(result) == [GIT, PYTHON, FASTAPI, DOCKER]
    dropped = (ChangeKind.DROPPED, ChangeReason.NOT_IN_GOAL)
    assert {skill: changes(result)[skill] for skill in (JAVASCRIPT, NODE, NEXT)} == {
        JAVASCRIPT: dropped,
        NODE: dropped,
        NEXT: dropped,
    }


SELF_REPORTED = StepStatus.DONE_SELF_REPORTED


def statuses(result: Replan | None) -> list[StepStatus]:
    assert result is not None
    return [step.status for step in result.steps]


def test_a_completed_step_is_kept_as_done_with_the_reason_completed() -> None:
    # Completing Git raised it to its target level in the profile.
    result = plan({GIT: Level.INTERMEDIATE}, previous=version_1(), done={1: SELF_REPORTED})

    assert skills(result) == [GIT, PYTHON, FASTAPI, DOCKER]
    assert statuses(result) == [SELF_REPORTED, *[StepStatus.PENDING] * 3]
    assert changes(result) == {
        GIT: (ChangeKind.KEPT, ChangeReason.COMPLETED),
        PYTHON: KEPT,
        FASTAPI: KEPT,
        DOCKER: KEPT,
    }


def test_done_steps_come_first_then_the_steps_still_to_do_in_order() -> None:
    result = plan({FASTAPI: Level.INTERMEDIATE}, previous=version_1(), done={3: SELF_REPORTED})

    assert skills(result) == [FASTAPI, GIT, PYTHON, DOCKER]
    assert result is not None
    assert [step.planned.position for step in result.steps] == [1, 2, 3, 4]


def git_done() -> tuple[VersionStep, ...]:
    """Version 2: Git completed, so raised to its target level in the profile."""
    completed = plan({GIT: Level.INTERMEDIATE}, previous=version_1(), done={1: SELF_REPORTED})
    assert completed is not None
    return completed.steps


def test_re_planning_a_version_with_a_done_step_and_nothing_new_makes_no_version() -> None:
    assert plan({GIT: Level.INTERMEDIATE}, previous=git_done()) is None


def test_a_done_step_is_never_lost_when_the_plan_changes_again() -> None:
    result = plan(
        {GIT: Level.INTERMEDIATE, FASTAPI: Level.EXPERT},  # FastAPI raised by hand
        previous=git_done(),
    )

    assert skills(result) == [GIT, PYTHON, DOCKER]
    assert statuses(result)[0] is SELF_REPORTED
    assert changes(result)[GIT] == (ChangeKind.KEPT, ChangeReason.COMPLETED)
    assert changes(result)[FASTAPI] == (ChangeKind.DROPPED, ChangeReason.AT_TARGET)


def test_a_done_step_whose_skill_is_excluded_leaves_the_path() -> None:
    result = plan({GIT: Level.INTERMEDIATE}, [GapAdjustment.exclude(GIT)], previous=git_done())

    assert skills(result) == [PYTHON, FASTAPI, DOCKER]
    assert changes(result)[GIT] == (ChangeKind.DROPPED, ChangeReason.EXCLUDED)


def test_a_skill_back_in_the_gap_is_added_as_needed_for_the_goal() -> None:
    previous = plan({DOCKER: Level.BEGINNER}, previous=version_1())  # Docker dropped
    assert previous is not None

    result = plan(previous=previous.steps)  # Docker removed from the profile again

    assert changes(result)[DOCKER] == (ChangeKind.ADDED, ChangeReason.NEEDED)


def test_the_path_length_counts_kept_done_steps_and_the_steps_still_to_do() -> None:
    raised: dict[SkillKey, Level] = {GIT: Level.INTERMEDIATE}

    def length(*adjustments: GapAdjustment) -> int:
        return path_length(git_done(), compute_gap(TARGETS, raised, GRAPH, adjustments))

    assert length() == 4  # Git done; Python, FastAPI, Docker to do
    assert length(GapAdjustment.add(NEXT, Level.BEGINNER)) == 7  # its two parents too
    assert length(GapAdjustment.add(GIT, Level.EXPERT)) == 5  # Git again, one level up
    assert length(GapAdjustment.exclude(GIT)) == 3  # the done step leaves too
