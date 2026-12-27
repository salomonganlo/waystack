"""JSON API, the developer's own changes to a gap (#259), through the HTTP seam."""

from typing import Any

import pytest
from fastapi.testclient import TestClient

from tests.acceptance.test_ai_call_limits import LimitedClient
from tests.acceptance.test_ai_call_limits import limited as limited
from tests.acceptance.test_api_roadmaps import (
    PYTHON_BACKEND,
    ROADMAPS,
    make_roadmap,
    problem_type,
    skill_ids,
)
from tests.acceptance.test_cap_gap import DOCKER, GIT, PYTHON
from tests.acceptance.test_cap_profile import choose_developer, create_developer

NEXT_JS = 113
STEPS = 7  # of the Python backend path of `make_roadmap`


def refused_fields(response: Any) -> list[str]:
    assert (response.status_code, problem_type(response)) == (422, "invalid-request")
    return [error["location"] for error in response.json()["errors"]]


def test_a_graph_skill_added_by_its_id_joins_the_gap_and_the_path(client: TestClient) -> None:
    url = make_roadmap(client)
    client.get(f"{url}/path")

    response = client.post(
        f"{url}/gap/additions", json={"skill_id": NEXT_JS, "level": "Intermediate"}
    )

    assert response.status_code == 200
    gap = response.json()
    assert gap == client.get(f"{url}/gap").json()
    (added,) = [item for item in gap["items"] if item["skill"]["skill_id"] == NEXT_JS]
    assert (added["added"], added["target_level"]) == (True, "Intermediate")
    assert [(a["kind"], a["skill"]["skill_id"], a["level"]) for a in gap["adjustments"]] == [
        ("add", NEXT_JS, "Intermediate")
    ]
    path = client.get(f"{url}/path").json()
    assert path["version"] == 2
    assert NEXT_JS in skill_ids(path["steps"])


def test_a_name_adds_the_graph_skill_it_names_or_a_custom_skill(client: TestClient) -> None:
    url = make_roadmap(client)

    client.post(f"{url}/gap/additions", json={"name": "next.js", "level": "Beginner"})
    gap = client.post(f"{url}/gap/additions", json={"name": " Rust ", "level": "Advanced"}).json()

    next_js, rust = (adjustment["skill"] for adjustment in gap["adjustments"])
    assert next_js["skill_id"] == NEXT_JS
    assert (rust["skill_id"], rust["label"]) == (None, "Rust")


@pytest.mark.parametrize(
    ("body", "location"),
    [
        ({"level": "Beginner"}, "body"),
        ({"skill_id": NEXT_JS, "name": "Rust", "level": "Beginner"}, "body"),
        ({"skill_id": 99999, "level": "Beginner"}, "body.skill_id"),
        ({"skill_id": "113", "level": "Beginner"}, "body.skill_id"),
        ({"name": "  ", "level": "Beginner"}, "body.name"),
        ({"name": "x" * 101, "level": "Beginner"}, "body.name"),
        ({"name": "Rust", "level": "Guru"}, "body.level"),
        ({"name": "Rust"}, "body.level"),
        ({"name": "Rust", "level": "Beginner", "years": 1}, "body.years"),
    ],
)
def test_a_refused_addition_names_its_field_and_changes_nothing(
    client: TestClient, body: dict[str, object], location: str
) -> None:
    url = make_roadmap(client)

    response = client.post(f"{url}/gap/additions", json=body)

    assert refused_fields(response) == [location]
    assert client.get(f"{url}/gap").json()["adjustments"] == []


def test_a_gap_item_is_excluded_by_its_skill_and_the_exclusion_undone(client: TestClient) -> None:
    url = make_roadmap(client)
    before = client.get(f"{url}/gap").json()

    excluded = client.post(f"{url}/gap/exclusions", json={"skill_id": DOCKER})

    assert excluded.status_code == 200
    assert DOCKER not in skill_ids(excluded.json()["items"])
    assert [skill["skill_id"] for skill in excluded.json()["excluded"]] == [DOCKER]
    (adjustment,) = excluded.json()["adjustments"]

    undone = client.delete(f"{url}/gap/adjustments/{adjustment['id']}")

    assert undone.status_code == 200
    assert undone.json() == before == client.get(f"{url}/gap").json()
    again = client.delete(f"{url}/gap/adjustments/{adjustment['id']}")
    assert (again.status_code, problem_type(again)) == (404, "not-found")


def test_an_added_custom_skill_is_excluded_by_its_id(client: TestClient) -> None:
    url = make_roadmap(client)
    gap = client.post(f"{url}/gap/additions", json={"name": "Rust", "level": "Beginner"}).json()
    rust = gap["adjustments"][0]["skill"]["custom_skill_id"]

    gap = client.post(f"{url}/gap/exclusions", json={"custom_skill_id": rust}).json()

    assert "Rust" not in skill_ids(gap["items"])
    assert [skill["custom_skill_id"] for skill in gap["excluded"]] == [rust]


@pytest.mark.parametrize(
    ("body", "location"),
    [
        ({}, "body"),
        ({"skill_id": GIT, "custom_skill_id": 1}, "body"),
        ({"skill_id": PYTHON}, "body.skill_id"),  # covered: not in the gap
        ({"skill_id": 2**70}, "body.skill_id"),
        ({"custom_skill_id": 999}, "body.custom_skill_id"),
    ],
)
def test_only_a_skill_of_the_gap_can_be_excluded(
    client: TestClient, body: dict[str, object], location: str
) -> None:
    url = make_roadmap(client)

    response = client.post(f"{url}/gap/exclusions", json=body)

    assert refused_fields(response) == [location]
    assert client.get(f"{url}/gap").json()["adjustments"] == []


def test_the_mandatory_skill_cannot_be_excluded(client: TestClient) -> None:
    url = make_roadmap(client)
    baseline = client.get(f"{url}/gap").json()["items"][-1]
    assert baseline["mandatory"] is True

    response = client.post(
        f"{url}/gap/exclusions", json={"custom_skill_id": baseline["skill"]["custom_skill_id"]}
    )

    assert refused_fields(response) == ["body.custom_skill_id"]
    assert "always part of the path" in response.json()["detail"]
    assert client.get(f"{url}/gap").json()["adjustments"] == []


def test_an_addition_past_the_step_limit_is_its_own_problem(limited: LimitedClient) -> None:
    client = limited(max_path_steps=STEPS)
    url = make_roadmap(client)

    response = client.post(f"{url}/gap/additions", json={"name": "Elixir", "level": "Beginner"})

    assert (response.status_code, problem_type(response)) == (409, "too-many-steps")
    assert f"past its limit of {STEPS} steps" in response.json()["detail"]
    assert client.get(f"{url}/gap").json()["adjustments"] == []


def test_undoing_an_exclusion_past_the_step_limit_is_the_same_problem(
    limited: LimitedClient,
) -> None:
    client = limited(max_path_steps=STEPS)
    url = make_roadmap(client)
    gap = client.post(f"{url}/gap/exclusions", json={"skill_id": DOCKER}).json()
    exclusion = gap["adjustments"][0]["id"]
    client.post(f"{url}/gap/additions", json={"name": "Elixir", "level": "Beginner"})

    response = client.delete(f"{url}/gap/adjustments/{exclusion}")

    assert (response.status_code, problem_type(response)) == (409, "too-many-steps")
    assert [s["skill_id"] for s in client.get(f"{url}/gap").json()["excluded"]] == [DOCKER]


def test_another_developers_gap_cannot_be_changed(client: TestClient) -> None:
    url = make_roadmap(client)
    gap = client.post(f"{url}/gap/exclusions", json={"skill_id": DOCKER}).json()
    adjustment = gap["adjustments"][0]["id"]
    sibling = client.post(ROADMAPS, json={"template_id": "ai-engineer"}).headers["location"]
    by_sibling = client.delete(f"{sibling}/gap/adjustments/{adjustment}")
    create_developer(client, "Grace Example", "grace@example.com")
    own = client.post(ROADMAPS, json=PYTHON_BACKEND).headers["location"]

    refused = [
        by_sibling,  # the same developer's, by another roadmap of theirs
        client.post(f"{url}/gap/additions", json={"name": "Rust", "level": "Beginner"}),
        client.post(f"{url}/gap/exclusions", json={"skill_id": GIT}),
        client.delete(f"{url}/gap/adjustments/{adjustment}"),
        client.delete(f"{own}/gap/adjustments/{adjustment}"),  # theirs, by our roadmap
    ]

    for response in refused:
        assert (response.status_code, problem_type(response)) == (404, "not-found")
    choose_developer(client)
    assert client.get(f"{url}/gap").json() == gap
