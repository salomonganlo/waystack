"""What the roadmap page shows, built from already-loaded data: no HTTP client, no database
(D20 loads, this builds)."""

from datetime import date, timedelta

from app.domain.path import Forecast, StepStatus
from app.domain.profile import GoalType, Level
from app.models import Roadmap, Step
from app.roadmap_page import path_forecast

TODAY = date(2026, 1, 5)


def step(position: int, status: StepStatus = StepStatus.PENDING) -> Step:
    return Step(
        position=position,
        skill_id=position,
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


def test_the_forecast_counts_only_the_steps_still_to_do() -> None:
    roadmap = Roadmap(developer_id=1, goal_type=GoalType.ROLE, goal_text="a", hours_per_week=10)
    steps = [step(1, StepStatus.DONE), step(2), step(3)]  # 40 h left at 10 h a week

    found = path_forecast(roadmap, steps, TODAY, None)

    assert found == Forecast(4, TODAY + timedelta(weeks=4), None)
