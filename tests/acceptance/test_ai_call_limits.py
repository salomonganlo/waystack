"""The limits on what one roadmap can make the app pay for (#223): the steps of a path,
the enrichment attempts of a path version, and one enrichment of a version at a time."""

from collections.abc import Callable, Iterator

import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.main import create_app
from app.web import get_github_client
from tests.acceptance.test_cap_agent import STEPS
from tests.acceptance.test_cap_gap import DOCKER, add_to_gap, rows, undo_url
from tests.acceptance.test_cap_path import open_python_backend
from tests.acceptance.test_cap_profile import HTMX
from tests.conftest import (
    CsrfTestClient,
    FakeGitHub,
    use_chat_models,
    use_link_reader,
    use_market_search,
    use_resource_search,
)

type LimitedClient = Callable[..., TestClient]


@pytest.fixture
def limited(settings: Settings, fake_github: FakeGitHub) -> Iterator[LimitedClient]:
    """Start the app with other limits, set as the environment sets them."""
    started: list[CsrfTestClient] = []

    def start(**limits: int) -> TestClient:
        app = create_app(settings.model_copy(update=limits))
        app.dependency_overrides[get_github_client] = lambda: fake_github
        client = CsrfTestClient(app)
        client.__enter__()
        started.append(client)
        use_chat_models(client)
        use_link_reader(client, None)
        use_resource_search(client, None)
        use_market_search(client, None)
        return client

    yield start
    for client in started:
        client.__exit__(None, None, None)


# --- The steps of a path -----------------------------------------------------------------


def test_a_custom_skill_past_the_path_limit_is_refused_with_a_message_and_not_stored(
    limited: LimitedClient,
) -> None:
    client = limited(max_path_steps=STEPS + 1)
    roadmap = open_python_backend(client)
    assert add_to_gap(client, roadmap, "Elixir").status_code == 200  # the last one that fits

    response = add_to_gap(client, roadmap, "Gleam")

    assert response.status_code == 422
    assert f"past its limit of {STEPS + 1} steps" in response.text
    page = client.get(roadmap).text
    assert "Gleam" not in rows(page, "data-gap-item")
    assert set(rows(page, "data-adjustment")) == {"Elixir"}
    assert len(rows(page, "data-step")) == STEPS + 1


def test_at_the_limit_a_change_that_adds_no_step_is_still_accepted(limited: LimitedClient) -> None:
    client = limited(max_path_steps=STEPS + 1)
    roadmap = open_python_backend(client)
    add_to_gap(client, roadmap, "Elixir")

    response = add_to_gap(client, roadmap, "Elixir", "Advanced")

    assert response.status_code == 200
    assert rows(response.text, "data-gap-item")["Elixir"]["target"] == "Advanced"


def test_undoing_an_exclusion_past_the_limit_is_refused_and_the_skill_stays_excluded(
    limited: LimitedClient,
) -> None:
    client = limited(max_path_steps=STEPS)
    roadmap = open_python_backend(client)
    client.post(f"{roadmap}/exclusions", data={"skill_id": DOCKER}, headers=HTMX)
    page = add_to_gap(client, roadmap, "Elixir").text  # takes the freed place

    response = client.post(undo_url(page, "exclude", DOCKER), headers=HTMX)

    assert response.status_code == 422
    assert f"past its limit of {STEPS} steps" in response.text
    assert DOCKER in rows(client.get(roadmap).text, "data-excluded-item")


def test_a_goal_larger_than_the_limit_keeps_all_its_steps_and_takes_no_more(
    limited: LimitedClient,
) -> None:
    client = limited(max_path_steps=2)
    roadmap = open_python_backend(client)

    response = add_to_gap(client, roadmap, "Elixir")

    assert response.status_code == 422
    assert len(rows(client.get(roadmap).text, "data-step")) == STEPS
