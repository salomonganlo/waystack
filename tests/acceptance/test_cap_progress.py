"""Capability 4 — progress check, through the HTTP seam (TestClient + temporary SQLite)."""

import re

from fastapi.testclient import TestClient

from tests.acceptance.test_cap_gap import rows
from tests.acceptance.test_cap_path import (
    API,
    GIT,
    HTMX,
    open_python_backend,
    rows_without_skill,
)
from tests.acceptance.test_cap_profile import profile_row


def completion_url(page: str, position: int) -> str:
    """The URL that self-reports the step at `position` as done."""
    match = re.search(rf'hx-post="([^"]+)" data-completes="{position}"', page)
    assert match, f"no completion button for step {position}"
    return match.group(1)


def complete(client: TestClient, page: str, position: int):
    return client.post(completion_url(page, position), headers=HTMX)


def test_completing_the_next_step_marks_it_raises_the_profile_and_moves_next(
    client: TestClient,
) -> None:
    page = client.get(open_python_backend(client)).text

    response = complete(client, page, 1)  # Git: Beginner → Intermediate

    assert response.status_code == 200
    assert "<html" not in response.text  # an HTMX partial
    steps = rows(response.text, "data-step")
    assert steps[GIT]["status"] == "done_self_reported"
    assert steps[GIT]["next"] == "false"
    assert steps[API]["next"] == "true"
    assert "self-reported" in response.text
    (progress,) = rows_without_skill(response.text, "data-progress")
    assert progress == {"done": "1", "total": "6"}
    git = profile_row(client.get("/profile").text, f'data-skill-id="{GIT}"')
    assert 'data-level="Intermediate"' in git
    assert 'data-years="1.0"' in git  # years are not changed
