"""Warn before leaving a page with unsaved answers (#187), through the HTTP seam.

The browser behaviour itself (the leave-page prompt) is checked live; these tests check
what the server renders and serves: every page loads the script, the forms with typed
answers opt in with `data-warn-unsaved`, and without JavaScript they work as before."""

import re

import pytest
from fastapi.testclient import TestClient

from tests.acceptance.test_cap_path import open_python_backend
from tests.acceptance.test_cap_profile import create_developer
from tests.conftest import opening_tags

SCRIPT = re.compile(r'<script src="([^"]*/static/js/unsaved-answers\.js)" defer></script>')
HTMX = {"HX-Request": "true"}


def unsaved_script(client: TestClient, page: str) -> str:
    """The unsaved-answers script the page loads, deferred so htmx is ready first."""
    found = SCRIPT.search(page)
    assert found is not None, "the page does not load the unsaved-answers script"
    response = client.get(found.group(1))
    assert response.status_code == 200
    assert "javascript" in response.headers["content-type"]
    return response.text


def test_every_page_loads_the_script_that_asks_before_leaving_a_dirty_form(
    client: TestClient,
) -> None:
    script = unsaved_script(client, client.get("/").text)

    assert "beforeunload" in script
    assert "[data-warn-unsaved]" in script
    # Submitting saves the answers: a plain submit, or an htmx request from the form.
    assert '"submit"' in script
    assert '"htmx:beforeRequest"' in script


@pytest.mark.parametrize("headers", [{}, HTMX], ids=["full-page", "htmx"])
def test_the_follow_up_questions_form_opts_in_and_still_posts_without_js(
    client: TestClient, headers: dict[str, str]
) -> None:
    create_developer(client)

    page = client.post(
        "/roadmaps/questions", data={"template_id": "python-backend"}, headers=headers
    ).text

    (form,) = opening_tags(page, "data-warn-unsaved")
    assert 'method="post" action="/roadmaps"' in form  # without JS it posts as before
    assert 'hx-post="/roadmaps"' in form


def test_the_goal_form_and_each_evidence_form_opt_in_too(client: TestClient) -> None:
    create_developer(client)
    (goal_form,) = opening_tags(client.get("/profile").text, "data-warn-unsaved")
    assert 'action="/roadmaps/questions"' in goal_form

    page = client.get(open_python_backend(client)).text

    evidence_forms = opening_tags(page, "data-evidence-for")
    assert len(evidence_forms) > 1
    assert all("data-warn-unsaved" in form for form in evidence_forms)
