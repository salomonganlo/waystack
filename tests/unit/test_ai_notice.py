"""The AI unavailable notice of the roadmap page: how its two sources make one reason (D6).

Sources: the goal's own fallback reason and the path version's enrichment reason. Pure: no HTTP
client, no database."""

import pytest

from app.domain.profile import GoalSource, GoalType
from app.models import PathVersion, Roadmap
from app.roadmap_page import Notice, ai_notice


def goal(source: GoalSource = GoalSource.TEMPLATE, reason: str | None = None) -> Roadmap:
    return Roadmap(
        developer_id=1,
        goal_type=GoalType.ROLE,
        goal_text="a goal",
        goal_source=source,
        ai_unavailable_reason=reason,
    )


def version(reason: str | None = None) -> PathVersion:
    return PathVersion(roadmap_id=1, number=1, ai_unavailable_reason=reason)


def test_a_goal_that_fell_back_shows_its_reason() -> None:
    assert ai_notice(goal(GoalSource.FALLBACK, "goal reason"), version()) == Notice("goal reason")


@pytest.mark.parametrize("source", [GoalSource.TEMPLATE, GoalSource.AI])
def test_no_source_applies_no_notice(source: GoalSource) -> None:
    assert ai_notice(goal(source, "ignored: the goal did not fall back"), version()) is None
    assert ai_notice(goal(source), version()) is None


@pytest.mark.parametrize("source", [GoalSource.TEMPLATE, GoalSource.AI])
def test_a_version_reason_shows_when_the_goal_did_not_fall_back(source: GoalSource) -> None:
    notice = ai_notice(goal(source, "ignored"), version("version reason"))

    assert notice == Notice("version reason")


def test_goal_and_version_reasons_are_joined_goal_first() -> None:
    notice = ai_notice(goal(GoalSource.FALLBACK, "goal reason"), version("version reason"))

    assert notice == Notice("goal reason; version reason")


def test_the_same_reason_of_goal_and_version_shows_once() -> None:
    notice = ai_notice(goal(GoalSource.FALLBACK, "same"), version("same"))

    assert notice == Notice("same")


@pytest.mark.parametrize(
    "version_reason",
    [
        "AI switched off; search unavailable",
        "3 of 7 steps kept their standard text (AI switched off)",
        "your AI allowance for today is used up; it resets on 7 June (UTC); AI switched off",
    ],
)
def test_a_goal_reason_the_version_reason_holds_shows_once(version_reason: str) -> None:
    fell_back = goal(GoalSource.FALLBACK, "AI switched off")

    assert ai_notice(fell_back, version(version_reason)) == Notice(version_reason)


def test_a_goal_that_fell_back_without_reason_still_shows_a_notice() -> None:
    assert ai_notice(goal(GoalSource.FALLBACK), version()) == Notice(None)
