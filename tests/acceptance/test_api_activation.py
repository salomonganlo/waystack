"""JSON API, switching the active roadmap (#259), through the HTTP seam."""

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.exc import IntegrityError

from app.roadmaps import Roadmaps
from tests.acceptance.test_api_roadmaps import (
    PYTHON_BACKEND,
    ROADMAPS,
    make_roadmap,
    problem_type,
)
from tests.acceptance.test_cap_profile import choose_developer, create_developer


def active_roadmaps(client: TestClient) -> list[int]:
    return [roadmap["id"] for roadmap in client.get(ROADMAPS).json() if roadmap["is_active"]]


def test_switching_makes_the_roadmap_the_only_active_one(client: TestClient) -> None:
    url = make_roadmap(client)
    client.post(ROADMAPS, json={"template_id": "ai-engineer"})
    client.get(f"{url}/path")  # planned, so that reading the list changes nothing
    first = client.get(url).json()
    assert first["is_active"] is False

    for _ in range(2):  # again changes nothing
        response = client.post(f"{url}/activation")

        assert response.status_code == 200
        assert response.json() == {**first, "is_active": True}
        assert active_roadmaps(client) == [first["id"]]
        assert client.get("/api/v1/profile").json()["active_roadmap_id"] == first["id"]


def test_a_switch_that_clashes_with_another_is_a_conflict(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    url = make_roadmap(client)

    def clash(*args: object) -> None:
        raise IntegrityError("update", {}, Exception("clash"))

    monkeypatch.setattr(Roadmaps, "activate", clash)

    response = client.post(f"{url}/activation")

    assert (response.status_code, problem_type(response)) == (409, "roadmaps-changed")


def test_another_developers_roadmap_cannot_be_made_active(client: TestClient) -> None:
    url = make_roadmap(client)
    client.post(ROADMAPS, json={"template_id": "ai-engineer"})
    theirs = active_roadmaps(client)
    create_developer(client, "Grace Example", "grace@example.com")
    client.post(ROADMAPS, json=PYTHON_BACKEND)
    own = active_roadmaps(client)

    response = client.post(f"{url}/activation")

    assert (response.status_code, problem_type(response)) == (404, "not-found")
    assert active_roadmaps(client) == own
    choose_developer(client)
    assert active_roadmaps(client) == theirs
