"""The AI unavailable notice of the roadmap page: which of its three sources wins (D6).

Sources: the goal's own fallback reason, the path version's enrichment reason, and the
explicit reason of the request. Pure: no HTTP client, no database."""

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


def test_the_request_reason_wins_over_goal_and_version() -> None:
    notice = ai_notice(
        goal(GoalSource.FALLBACK, "goal reason"), version("version reason"), "request reason"
    )

    assert notice == Notice("request reason")


def test_a_goal_that_fell_back_shows_its_reason() -> None:
    assert ai_notice(goal(GoalSource.FALLBACK, "goal reason"), None, None) == Notice("goal reason")


@pytest.mark.parametrize("source", [GoalSource.TEMPLATE, GoalSource.AI])
def test_no_source_applies_no_notice(source: GoalSource) -> None:
    assert ai_notice(goal(source, "ignored: the goal did not fall back"), None, None) is None
    assert ai_notice(goal(source), version(), None) is None


@pytest.mark.parametrize("source", [GoalSource.TEMPLATE, GoalSource.AI])
def test_a_version_reason_shows_when_the_goal_did_not_fall_back(source: GoalSource) -> None:
    notice = ai_notice(goal(source, "ignored"), version("version reason"), None)

    assert notice == Notice("version reason")


def test_a_version_is_ignored_when_not_given() -> None:
    assert ai_notice(goal(), None, None) is None


def test_goal_and_version_reasons_are_joined_goal_first() -> None:
    notice = ai_notice(goal(GoalSource.FALLBACK, "goal reason"), version("version reason"), None)

    assert notice == Notice("goal reason; version reason")


def test_the_same_reason_of_goal_and_version_shows_once() -> None:
    notice = ai_notice(goal(GoalSource.FALLBACK, "same"), version("same"), None)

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

    assert ai_notice(fell_back, version(version_reason), None) == Notice(version_reason)


def test_a_goal_that_fell_back_without_reason_still_shows_a_notice() -> None:
    assert ai_notice(goal(GoalSource.FALLBACK), version(), None) == Notice(None)


def test_a_blank_request_reason_does_not_override() -> None:
    notice = ai_notice(goal(GoalSource.FALLBACK, "goal reason"), None, "")

    assert notice == Notice("goal reason")
