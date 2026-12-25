"""JSON API, skill profile (#259), through the HTTP seam (TestClient + temporary SQLite)."""

from collections.abc import Iterator
from typing import Any, cast

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import Connection, Engine, event, text
from sqlalchemy.exc import IntegrityError

from tests.acceptance.test_cap_gap import API, FASTAPI, GIT, PYTHON
from tests.acceptance.test_cap_profile import add_graph_skill, create_developer

SKILLS = "/api/v1/profile/skills"
CUSTOM_SKILLS = "/api/v1/profile/custom-skills"
PROBLEM_JSON = "application/problem+json"


def test_a_new_profile_has_a_name_and_no_skills_or_goal(client: TestClient) -> None:
    create_developer(client)

    response = client.get("/api/v1/profile")

    assert response.status_code == 200
    assert response.json() == {
        "display_name": "Ada Example",
        "skills": [],
        "active_roadmap_id": None,
    }


def test_a_graph_skill_added_through_the_api_shows_there_and_on_the_page(
    client: TestClient,
) -> None:
    create_developer(client)

    added = client.post(SKILLS, json={"skill_id": FASTAPI, "level": "Advanced", "years": 3})

    assert added.status_code == 201
    skill = added.json()
    assert added.headers["location"] == f"{SKILLS}/{skill['id']}"
    assert {key: value for key, value in skill.items() if key != "id"} == {
        "skill": {"skill_id": FASTAPI, "custom_skill_id": None, "label": "Python › FastAPI"},
        "level": "Advanced",
        "years": 3,
        "source": "manual",
    }
    assert client.get("/api/v1/profile").json()["skills"] == [skill]
    assert f'data-skill-id="{FASTAPI}"' in client.get("/profile").text


def test_adding_a_skill_again_updates_it_in_place(client: TestClient) -> None:
    create_developer(client)
    first = client.post(SKILLS, json={"skill_id": PYTHON, "level": "Beginner", "years": 1})

    again = client.post(SKILLS, json={"skill_id": PYTHON, "level": "Advanced", "years": 4})

    assert again.status_code == 200
    assert again.json() == {**first.json(), "level": "Advanced", "years": 4}
    assert len(client.get("/api/v1/profile").json()["skills"]) == 1


def test_a_skill_another_request_added_first_is_a_conflict(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    create_developer(client)

    def lose_the_race(*args: object, **kwargs: object) -> bool:
        raise IntegrityError("insert", {}, Exception("clash"))

    monkeypatch.setattr("app.api.v1.profile.upsert_profile_skill", lose_the_race)

    response = client.post(SKILLS, json={"skill_id": PYTHON, "level": "Beginner", "years": 1})

    assert response.status_code == 409
    assert response.json()["type"] == "urn:waystack:problem:profile-changed"


def test_a_custom_skill_is_added_by_name(client: TestClient) -> None:
    create_developer(client)

    added = client.post(CUSTOM_SKILLS, json={"name": " Rust ", "level": "Expert", "years": 5})

    assert added.status_code == 201
    assert added.json()["skill"]["label"] == "Rust"
    assert added.json()["skill"]["skill_id"] is None
    assert added.json()["skill"]["custom_skill_id"] is not None


def test_a_skill_is_rated_again_and_removed(client: TestClient) -> None:
    create_developer(client)
    added = client.post(SKILLS, json={"skill_id": GIT, "level": "Beginner", "years": 0})
    url = added.headers["location"]

    rated = client.put(url, json={"level": "Intermediate", "years": 2})
    removed = client.delete(url)

    assert rated.status_code == 200
    assert rated.json() == {**added.json(), "level": "Intermediate", "years": 2}
    assert removed.status_code == 204
    assert removed.content == b""
    assert client.get("/api/v1/profile").json()["skills"] == []
    assert client.delete(url).status_code == 404


@pytest.mark.parametrize(
    ("url", "body", "location"),
    [
        (SKILLS, {"skill_id": 999_999, "level": "Beginner", "years": 0}, "body.skill_id"),
        (SKILLS, {"skill_id": PYTHON, "level": "Guru", "years": 0}, "body.level"),
        (SKILLS, {"skill_id": PYTHON, "level": "Beginner", "years": 51}, "body.years"),
        (SKILLS, {"skill_id": PYTHON, "level": "Beginner", "years": 1.5}, "body.years"),
        (SKILLS, {"skill_id": PYTHON, "level": "Beginner", "years": "3"}, "body.years"),
        (SKILLS, {"skill_id": PYTHON, "level": "Beginner"}, "body.years"),
        (SKILLS, {"skill_id": PYTHON, "level": "Beginner", "years": 1, "x": 1}, "body.x"),
        (CUSTOM_SKILLS, {"name": "  ", "level": "Beginner", "years": 0}, "body.name"),
        (CUSTOM_SKILLS, {"name": "x" * 61, "level": "Beginner", "years": 0}, "body.name"),
        (CUSTOM_SKILLS, {"name": "python", "level": "Beginner", "years": 0}, "body.name"),
    ],
)
def test_a_refused_skill_says_which_field_and_stores_nothing(
    client: TestClient, url: str, body: dict[str, object], location: str
) -> None:
    create_developer(client)

    response = client.post(url, json=body)

    assert response.status_code == 422
    assert response.headers["content-type"] == PROBLEM_JSON
    problem = response.json()
    assert problem["type"] == "urn:waystack:problem:invalid-request"
    assert problem["status"] == 422
    assert [error["location"] for error in problem["errors"]] == [location]
    assert client.get("/api/v1/profile").json()["skills"] == []


def test_another_developers_profile_skill_is_not_found_and_stays_as_it_is(
    client: TestClient,
) -> None:
    create_developer(client)
    url = client.post(SKILLS, json={"skill_id": GIT, "level": "Beginner", "years": 1}).headers[
        "location"
    ]
    mine = client.get("/api/v1/profile").json()
    create_developer(client, "Grace Example", "grace@example.com")

    rated = client.put(url, json={"level": "Expert", "years": 9})
    removed = client.delete(url)

    for response in (rated, removed):
        assert response.status_code == 404
        assert response.json()["type"] == "urn:waystack:problem:not-found"
    assert client.get("/api/v1/profile").json()["skills"] == []
    assert client.post("/developers/1/select").status_code == 200
    assert client.get("/api/v1/profile").json() == mine


@pytest.fixture
def removed_meanwhile(client: TestClient) -> Iterator[None]:
    """Another request removes the profile skill just before this one's update reaches it."""
    engine: Engine = cast(FastAPI, client.app).state.engine

    def remove_first(connection: Connection, cursor: Any, statement: str, *args: Any) -> None:
        if statement.startswith("UPDATE profileskill"):
            with engine.begin() as other:
                other.execute(text("DELETE FROM profileskill"))

    event.listen(engine, "before_cursor_execute", remove_first)
    yield
    event.remove(engine, "before_cursor_execute", remove_first)


def test_rating_a_skill_that_another_request_removes_meanwhile_is_not_found(
    client: TestClient, removed_meanwhile: None
) -> None:
    create_developer(client)
    added = client.post(SKILLS, json={"skill_id": GIT, "level": "Beginner", "years": 1})

    response = client.put(added.headers["location"], json={"level": "Expert", "years": 9})

    assert response.status_code == 404
    assert response.json()["type"] == "urn:waystack:problem:not-found"


def test_the_page_answers_the_same_race_as_any_missing_skill(
    client: TestClient, removed_meanwhile: None
) -> None:
    create_developer(client)
    add_graph_skill(client, GIT, "Beginner", "1")
    (skill,) = client.get("/api/v1/profile").json()["skills"]
    form = {"level": "Expert", "years": "9"}

    response = client.put(f"/profile/skills/{skill['id']}", data=form)

    assert response.status_code == 404
    assert response.json() == {"detail": "No such skill in your profile."}


def test_adding_a_skill_again_while_another_request_removes_it_is_a_conflict(
    client: TestClient, removed_meanwhile: None
) -> None:
    create_developer(client)
    client.post(SKILLS, json={"skill_id": GIT, "level": "Beginner", "years": 1})

    response = client.post(SKILLS, json={"skill_id": GIT, "level": "Expert", "years": 9})

    assert response.status_code == 409
    assert response.json()["type"] == "urn:waystack:problem:profile-changed"


def test_the_skill_graph_is_searched_by_label(client: TestClient) -> None:
    create_developer(client)

    everything = client.get("/api/v1/skills").json()
    found = client.get("/api/v1/skills", params={"q": "rest"}).json()

    assert len(everything) == 100
    assert {"skill_id": API, "label": "API"} in everything
    assert found == [{"skill_id": 377, "label": "API › REST API"}]


def test_a_profile_change_through_the_api_re_plans_the_active_roadmap(client: TestClient) -> None:
    create_developer(client)
    page = client.post("/roadmaps", data={"template_id": "python-backend"}).url.path

    client.post(SKILLS, json={"skill_id": PYTHON, "level": "Expert", "years": 9})

    assert client.get(f"{page}/versions/2").status_code == 200  # stored by the change


def test_the_api_reads_skills_added_on_the_page(client: TestClient) -> None:
    create_developer(client)
    add_graph_skill(client, PYTHON, "Advanced", "4")

    (skill,) = client.get("/api/v1/profile").json()["skills"]

    assert (skill["skill"]["skill_id"], skill["level"], skill["years"]) == (PYTHON, "Advanced", 4)
