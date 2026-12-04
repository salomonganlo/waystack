"""Capability 4 — progress check, through the HTTP seam (TestClient + temporary SQLite)."""

import re
import threading
from dataclasses import replace
from typing import cast

import httpx2  # the HTTP client TestClient is built on
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlmodel import Session

from app.api.roadmaps import current_path, roadmap_gap
from app.domain.evidence import ReviewAnswer, Verdict
from app.models import Developer, Roadmap
from tests.acceptance.test_cap_gap import rows
from tests.acceptance.test_cap_path import (
    API,
    GIT,
    HTMX,
    open_python_backend,
    rows_without_skill,
)
from tests.acceptance.test_cap_profile import add_graph_skill, create_developer, profile_row
from tests.conftest import FakeChatModel, use_chat_models


def completion_url(page: str, position: int) -> str:
    """The URL that self-reports the step at `position` as done."""
    match = re.search(rf'hx-post="([^"]+)" data-completes="{position}"', page)
    assert match, f"no completion button for step {position}"
    return match.group(1)


def complete(client: TestClient, page: str, position: int) -> httpx2.Response:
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


def test_a_skill_missing_from_the_profile_is_added_at_the_target_level(
    client: TestClient,
) -> None:
    page = complete(client, client.get(open_python_backend(client)).text, 1).text

    complete(client, page, 2)  # API: missing → Beginner (implied by REST API)

    api = profile_row(client.get("/profile").text, f'data-skill-id="{API}"')
    for shown in ('data-level="Beginner"', 'data-years="0.0"', 'data-source="progress"'):
        assert shown in api


def test_a_higher_level_already_in_the_profile_is_kept(client: TestClient) -> None:
    page = complete(client, client.get(open_python_backend(client)).text, 1).text
    add_graph_skill(client, API, "Expert", "6")  # raised by hand after the path was made

    complete(client, page, 2)  # API: target Beginner

    api = profile_row(client.get("/profile").text, f'data-skill-id="{API}"')
    for shown in ('data-level="Expert"', 'data-years="6.0"', 'data-source="manual"'):
        assert shown in api


def test_completing_a_step_that_is_done_already_returns_the_same_view(
    client: TestClient,
) -> None:
    page = client.get(open_python_backend(client)).text
    first = complete(client, page, 1)

    again = complete(client, page, 1)

    assert again.status_code == 200
    assert again.text == first.text
    (progress,) = rows_without_skill(again.text, "data-progress")
    assert progress == {"done": "1", "total": "6"}


def test_completing_a_done_step_again_leaves_the_profile_alone(client: TestClient) -> None:
    page = client.get(open_python_backend(client)).text
    complete(client, page, 1)
    add_graph_skill(client, GIT, "Beginner", "1")  # lowered by hand after completing

    complete(client, page, 1)

    git = profile_row(client.get("/profile").text, f'data-skill-id="{GIT}"')
    assert 'data-level="Beginner"' in git


def test_a_developer_cannot_complete_a_step_of_another_developers_roadmap(
    client: TestClient,
) -> None:
    url = completion_url(client.get(open_python_backend(client)).text, 1)
    create_developer(client, "Bo Example", "bo@example.com")

    response = client.post(url, headers=HTMX)

    assert response.status_code == 404
    assert "No such roadmap" in response.text


def test_an_unknown_step_of_the_developers_roadmap_returns_404(client: TestClient) -> None:
    roadmap = open_python_backend(client)

    response = client.post(f"{roadmap}/steps/999/completion", headers=HTMX)

    assert response.status_code == 404


def test_progress_counts_up_to_roadmap_complete_with_no_next_step(client: TestClient) -> None:
    roadmap = open_python_backend(client)
    page = client.get(roadmap).text
    assert "Roadmap complete" not in page

    for done in range(1, 7):
        page = complete(client, page, done).text
        (progress,) = rows_without_skill(page, "data-progress")
        assert progress == {"done": str(done), "total": "6"}
        steps = rows(page, "data-step")
        assert [step["status"] for step in steps.values()].count("pending") == 6 - done
        if done < 6:
            assert list(steps.values())[done]["next"] == "true"  # the first not done

    assert "Roadmap complete" in page
    assert all(step["next"] == "false" for step in rows(page, "data-step").values())
    assert "data-completes" not in page
    assert "Roadmap complete" in client.get(roadmap).text


def test_a_page_view_racing_a_completion_does_not_undo_it(client: TestClient) -> None:
    roadmap_url = open_python_backend(client)
    page = client.get(roadmap_url).text
    app = cast(FastAPI, client.app)
    graph = app.state.skill_graph

    with Session(app.state.engine) as view:  # a page view, in its own session
        roadmap = view.get(Roadmap, int(roadmap_url.rsplit("/", 1)[1]))
        assert roadmap is not None
        developer = view.get(Developer, roadmap.developer_id)
        assert developer is not None
        gap = roadmap_gap(view, graph, developer, roadmap)
        # Reads version 1 with no step done, and holds it, as a request does mid-call.
        stale = current_path(view, graph, roadmap, gap)
        assert not any(step.is_done for step in stale.steps)

        complete(client, page, 1)  # meanwhile, Git is completed and Git leaves the gap

        current_path(view, graph, roadmap, replace(gap, items=gap.items[1:]))

    steps = rows(client.get(roadmap_url).text, "data-step")
    assert steps[GIT]["status"] == "done_self_reported"
    assert next(iter(steps)) == GIT


def test_a_completion_waits_for_a_simultaneous_write_instead_of_failing(
    client: TestClient,
) -> None:
    page = client.get(open_python_backend(client)).text
    engine = cast(FastAPI, client.app).state.engine

    with engine.connect() as other:  # another request is writing, and holds the lock
        other.execute(text("UPDATE roadmap SET hours_per_week = hours_per_week"))
        finish = threading.Timer(0.3, other.commit)
        finish.start()
        try:
            response = complete(client, page, 1)
        finally:
            finish.join()

    assert response.status_code == 200
    assert rows(response.text, "data-step")[GIT]["status"] == "done_self_reported"


# Evidence: the developer submits a written answer (and optionally a public link) for a
# step's checkpoint, and the review decides whether the step is done.

EVIDENCE = "I built a small FastAPI service and wrote tests for each endpoint."


def evidence_url(page: str, position: int) -> str:
    """The URL that submits evidence for the step at `position`."""
    match = re.search(rf'hx-post="([^"]+)" data-evidence-for="{position}"', page)
    assert match, f"no evidence form for step {position}"
    return match.group(1)


def submit_evidence(
    client: TestClient, page: str, position: int, text: str = EVIDENCE, link: str = ""
) -> httpx2.Response:
    return client.post(
        evidence_url(page, position), data={"text": text, "link": link}, headers=HTMX
    )


@pytest.mark.parametrize(
    ("text", "link", "error"),
    [
        ("Too short.", "", "Write 20 to 10,000 characters"),
        ("x" * 10_001, "", "Write 20 to 10,000 characters"),
        ("   " + "x" * 19 + "   ", "", "Write 20 to 10,000 characters"),  # spaces don't count
        (EVIDENCE, "ftp://example.com/repo", "The link must start with http:// or https://"),
        (EVIDENCE, "javascript:alert(1)", "The link must start with http:// or https://"),
        (EVIDENCE, "not a link", "The link must start with http:// or https://"),
    ],
)
def test_invalid_evidence_re_renders_the_step_with_the_error(
    client: TestClient, text: str, link: str, error: str
) -> None:
    page = client.get(open_python_backend(client)).text

    response = submit_evidence(client, page, 1, text, link)

    assert response.status_code == 422
    (shown,) = rows_without_skill(response.text, "data-evidence-error")
    assert shown == {"evidence-error": str(1)}
    assert error in response.text
    assert rows(response.text, "data-step")[GIT]["status"] == "pending"
    assert "data-evidence-attempt" not in response.text


HINT = "Add a test for the 404 path of your GET endpoint, then submit again."


def attempts(page: str) -> list[dict[str, str]]:
    """The listed evidence attempts, newest first."""
    return rows_without_skill(page, "data-evidence-attempt")


def test_a_not_yet_review_keeps_the_step_pending_shows_the_hint_and_lists_the_attempt(
    client: TestClient,
) -> None:
    roadmap = open_python_backend(client)
    page = client.get(roadmap).text
    use_chat_models(client, FakeChatModel(answer=ReviewAnswer(verdict=Verdict.NOT_YET, hint=HINT)))

    response = submit_evidence(client, page, 1)

    assert response.status_code == 200
    steps = rows(response.text, "data-step")
    assert steps[GIT]["status"] == "pending"
    assert steps[GIT]["next"] == "true"
    assert HINT in response.text
    assert attempts(response.text) == [
        {"evidence-attempt": "1", "verdict": "not_yet", "ai": "true", "link-read": "none"}
    ]
    assert EVIDENCE in response.text  # the attempt shows what was submitted
    git = profile_row(client.get("/profile").text, f'data-skill-id="{GIT}"')
    assert 'data-level="Beginner"' in git

    again = submit_evidence(client, client.get(roadmap).text, 1)

    assert [attempt["evidence-attempt"] for attempt in attempts(again.text)] == ["2", "1"]


def test_a_done_review_completes_the_step_raises_the_level_and_moves_next(
    client: TestClient,
) -> None:
    page = client.get(open_python_backend(client)).text
    use_chat_models(client, FakeChatModel(answer=ReviewAnswer(verdict=Verdict.DONE)))

    response = submit_evidence(client, page, 1)  # Git: Beginner → Intermediate

    assert response.status_code == 200
    steps = rows(response.text, "data-step")
    assert steps[GIT]["status"] == "done"  # reviewed, not self-reported
    assert steps[GIT]["next"] == "false"
    assert steps[API]["next"] == "true"
    assert "Done · self-reported" not in response.text
    assert attempts(response.text) == [
        {"evidence-attempt": "1", "verdict": "done", "ai": "true", "link-read": "none"}
    ]
    (progress,) = rows_without_skill(response.text, "data-progress")
    assert progress == {"done": "1", "total": "6"}
    git = profile_row(client.get("/profile").text, f'data-skill-id="{GIT}"')
    assert 'data-level="Intermediate"' in git


def test_evidence_for_a_step_that_is_done_already_is_not_reviewed(client: TestClient) -> None:
    page = client.get(open_python_backend(client)).text
    complete(client, page, 1)
    model = FakeChatModel(answer=ReviewAnswer(verdict=Verdict.NOT_YET, hint=HINT))
    use_chat_models(client, model)

    response = submit_evidence(client, page, 1)

    assert response.status_code == 200
    assert rows(response.text, "data-step")[GIT]["status"] == "done_self_reported"
    assert attempts(response.text) == []
    assert model.received == []
