"""The roadmap page's template context, built from already-loaded data: no HTTP client,
no database (D20 loads, this builds)."""

from datetime import date, timedelta

import pytest

from app.config import PROJECT_ROOT
from app.domain.gap import Gap, GapItem
from app.domain.path import Forecast, StepStatus
from app.domain.profile import GoalSource, GoalType, Level
from app.domain.skill_graph import load_skill_graph
from app.models import Developer, PathVersion, Roadmap, RoadmapTarget, Step
from app.roadmap_page import (
    EvidenceFeedback,
    GapRow,
    GoalTargetRow,
    StepRow,
    roadmap_page_context,
)

TODAY = date(2026, 1, 5)


def step(position: int, skill_id: int, status: StepStatus = StepStatus.PENDING) -> Step:
    return Step(
        position=position,
        skill_id=skill_id,
        current_level=None,
        target_level=Level.INTERMEDIATE,
        objective="learn it",
        checkpoint="show it",
        why_now="first",
        resources=[],
        estimate_hours=20,
        estimate_weeks=2,
        status=status,
    )


def roadmap(source: GoalSource = GoalSource.TEMPLATE, reason: str | None = None) -> Roadmap:
    return Roadmap(
        developer_id=1,
        goal_type=GoalType.ROLE,
        goal_text="a goal",
        goal_source=source,
        ai_unavailable_reason=reason,
        hours_per_week=10,
    )


def version(
    steps: list[Step], reason: str | None = None, enrichment_attempts: int = 0
) -> PathVersion:
    return PathVersion(
        roadmap_id=1,
        number=1,
        steps=steps,
        ai_unavailable_reason=reason,
        enrichment_attempts=enrichment_attempts,
    )


graph = load_skill_graph(PROJECT_ROOT / "skills.json")


def build(**overrides: object) -> dict[str, object]:
    arguments: dict[str, object] = {
        "developer": Developer(display_name="Ada", email="ada@example.com"),
        "roadmap": roadmap(),
        "gap": Gap(items=(), covered=()),
        "adjustments": [],
        "version": version([]),
        "attempts": {},
        "version_numbers": [1],
        "graph": graph,
        "goal_template_name": None,
        "label": lambda skill: f"skill {skill}",
        "today": TODAY,
    }
    return roadmap_page_context(**{**arguments, **overrides})  # pyright: ignore[reportArgumentType]


def test_the_first_pending_step_is_next_and_progress_counts_done_steps() -> None:
    done, first, second = step(1, 1, StepStatus.DONE), step(2, 2), step(3, 3)

    context = build(version=version([done, first, second]))

    assert context["step_rows"] == [
        StepRow(done, "skill 1", False),
        StepRow(first, "skill 2", True),
        StepRow(second, "skill 3", False),
    ]
    assert context["upcoming_step"] is first
    assert context["next_label"] == "skill 2"
    assert (context["progress"].done, context["progress"].total) == (1, 3)  # pyright: ignore[reportAttributeAccessIssue]


def test_gap_covered_and_excluded_skills_carry_their_labels() -> None:
    missing = GapItem(1, None, Level.INTERMEDIATE, implied=False, priority=0)
    covered = GapItem(2, Level.ADVANCED, Level.INTERMEDIATE, implied=False, priority=1)

    context = build(gap=Gap(items=(missing,), covered=(covered,), excluded=(3,)))

    assert context["gap_rows"] == [GapRow(missing, "skill 1")]
    assert context["covered_rows"] == [GapRow(covered, "skill 2")]
    assert context["excluded"] == [(3, "skill 3")]


def test_the_forecast_counts_only_the_steps_still_to_do() -> None:
    steps = [step(1, 1, StepStatus.DONE), step(2, 2), step(3, 3)]

    context = build(version=version(steps))  # 40 h left at 10 h a week

    assert context["forecast"] == Forecast(4, TODAY + timedelta(weeks=4), None)


def test_a_template_goal_shows_no_goal_source() -> None:
    context = build(roadmap=roadmap(GoalSource.TEMPLATE))

    assert "goal_target_rows" not in context
    assert "goal_template_name" not in context


@pytest.mark.parametrize("source", [GoalSource.AI, GoalSource.FALLBACK])
def test_a_free_text_goal_shows_its_targets_and_closest_template(source: GoalSource) -> None:
    free_text = roadmap(source)
    target = RoadmapTarget(skill_id=5, level=Level.BEGINNER, priority=0)
    free_text.targets = [target]

    context = build(roadmap=free_text, goal_template_name="Backend developer")

    assert context["goal_target_rows"] == [GoalTargetRow(target, "skill 5")]
    assert context["goal_template_name"] == "Backend developer"


def test_a_gap_view_has_no_notice_when_nothing_applies() -> None:
    context = build()

    assert (context["ai_unavailable"], context["ai_unavailable_reason"]) == (False, None)
    assert context["ai_notice_oob"] is False


def test_a_goal_that_fell_back_shows_the_notice_even_in_the_gap_view_alone() -> None:
    context = build(roadmap=roadmap(GoalSource.FALLBACK, "goal reason"))

    assert (context["ai_unavailable"], context["ai_unavailable_reason"]) == (True, "goal reason")
    assert context["ai_notice_oob"] is False


def test_the_version_reason_shows_on_the_page_only() -> None:
    failing = version([], reason="version reason")

    assert build(version=failing)["ai_unavailable"] is False
    page = build(version=failing, page=True)
    assert (page["ai_unavailable"], page["ai_unavailable_reason"]) == (True, "version reason")


def test_enrichment_notice_shows_the_version_reason_and_swaps_out_of_band() -> None:
    context = build(version=version([], reason="version reason"), enriched_version=1)

    assert (context["ai_unavailable"], context["ai_unavailable_reason"]) == (
        True,
        "version reason",
    )
    assert context["ai_notice_oob"] is True


def test_enrichment_notice_swaps_an_empty_notice_to_clear_the_slot() -> None:
    context = build(enriched_version=1)

    assert context["ai_unavailable"] is False
    assert context["ai_notice_oob"] is True


def test_the_request_reason_replaces_the_page_notice_and_swaps_out_of_band() -> None:
    context = build(
        roadmap=roadmap(GoalSource.FALLBACK, "goal reason"),
        version=version([], reason="version reason"),
        page=True,
        ai_unavailable_reason="request reason",
    )

    assert (context["ai_unavailable"], context["ai_unavailable_reason"]) == (
        True,
        "request reason",
    )
    assert context["ai_notice_oob"] is True


def test_a_page_enriches_by_itself_and_a_gap_view_only_before_its_first_attempt() -> None:
    assert build(page=True, version=version([], enrichment_attempts=2))["auto_enrich"] is True
    assert build(version=version([], enrichment_attempts=0))["auto_enrich"] is True
    assert build(version=version([], enrichment_attempts=1))["auto_enrich"] is False


def test_an_enrichment_answer_asks_by_itself_only_for_another_version() -> None:
    untried = version([])  # number 1

    assert build(version=untried, enriched_version=1)["auto_enrich"] is False
    assert build(version=untried, enriched_version=2)["auto_enrich"] is True  # re-planned


def test_the_header_is_swapped_out_of_band_for_the_gap_view_alone() -> None:
    assert build(page=True)["header_oob"] is False
    assert build()["header_oob"] is True


def test_error_and_feedback_pass_through() -> None:
    feedback = EvidenceFeedback(1, errors=("too short",))

    context = build(error="no such skill", feedback=feedback)

    assert context["error"] == "no such skill"
    assert context["feedback"] is feedback
