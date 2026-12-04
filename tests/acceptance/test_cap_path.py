"""Capability 3 — learning path, through the HTTP seam (TestClient + temporary SQLite)."""

from datetime import date, timedelta

import pytest
from fastapi.testclient import TestClient

from tests.acceptance.test_cap_profile import create_developer

HTMX = {"HX-Request": "true"}


def test_choosing_a_goal_asks_hours_per_week_target_date_and_format(client: TestClient) -> None:
    create_developer(client)

    page = client.get("/profile").text

    assert 'name="hours_per_week" type="number" min="1" max="60" value="5"' in page
    assert 'name="target_date" type="date"' in page
    for value in ("video", "reading", "hands-on"):
        assert f'<option value="{value}"' in page


HOURS_ERROR = "Hours per week must be a whole number from 1 to 60."
DATE_ERROR = "The target date must be a date in the future."
FORMAT_ERROR = "Choose a preferred format: video, reading or hands-on."


@pytest.mark.parametrize(
    ("field", "value", "message"),
    [
        ("hours_per_week", "0", HOURS_ERROR),
        ("hours_per_week", "61", HOURS_ERROR),
        ("hours_per_week", "2.5", HOURS_ERROR),
        ("hours_per_week", "five", HOURS_ERROR),
        ("target_date", date.today().isoformat(), DATE_ERROR),
        ("target_date", (date.today() - timedelta(days=3)).isoformat(), DATE_ERROR),
        ("target_date", "next spring", DATE_ERROR),
        ("preferred_format", "podcast", FORMAT_ERROR),
    ],
)
def test_invalid_answers_re_render_the_goal_form_with_errors_and_store_nothing(
    client: TestClient, field: str, value: str, message: str
) -> None:
    create_developer(client)
    answers = {"hours_per_week": "8", "target_date": "", "preferred_format": "video"}

    response = client.post(
        "/roadmaps",
        data={"template_id": "python-backend", **answers, field: value},
        headers=HTMX,
    )

    assert response.status_code == 422
    assert 'id="goal-panel"' in response.text
    assert message in response.text
    assert f'value="{value}"' in response.text or field == "preferred_format"
    assert 'name="template_id"' in client.get("/profile").text  # no roadmap was made
