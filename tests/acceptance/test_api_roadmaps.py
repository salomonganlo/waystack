"""JSON API, goals, gap, learning path and progress (#259), through the HTTP seam."""

from datetime import date
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.exc import IntegrityError

from app.roadmaps import Roadmaps
from tests.acceptance.test_cap_gap import (
    AI_CODING,
    API,
    DOCKER,
    FASTAPI,
    GIT,
    POSTGRESQL,
    PYTHON,
    REST_API,
    SQL,
    TEMPLATE_IDS,
)
from tests.acceptance.test_cap_profile import add_graph_skill, create_developer
from tests.conftest import FakeChatModel, server_error, use_chat_models

ROADMAPS = "/api/v1/roadmaps"
PYTHON_BACKEND = {"template_id": "python-backend"}


def make_roadmap(client: TestClient, **answers: object) -> str:
    """The URL of a Python backend roadmap of a developer who knows Python and SQL, and
    some Git: the profile of the pages' own path tests."""
    create_developer(client)
    add_graph_skill(client, PYTHON, "Advanced", "4")
    add_graph_skill(client, SQL, "Intermediate", "2")
    add_graph_skill(client, GIT, "Beginner", "1")
    response = client.post(ROADMAPS, json={**PYTHON_BACKEND, **answers})
    assert response.status_code == 201, response.text
    return response.headers["location"]


def skill_ids(rows: list[dict[str, Any]]) -> list[int | str]:
    """Each row's graph skill ID, or its label for a custom skill."""
    return [row["skill"]["skill_id"] or row["skill"]["label"] for row in rows]


def problem_type(response: Any) -> str:
    assert response.headers["content-type"] == "application/problem+json"
    return response.json()["type"].removeprefix("urn:waystack:problem:")


def test_the_goal_templates_are_listed_with_their_target_skills(client: TestClient) -> None:
    create_developer(client)

    templates = client.get("/api/v1/goal-templates").json()

    assert [template["id"] for template in templates] == TEMPLATE_IDS
    assert (templates[0]["name"], templates[0]["goal_type"]) == ("Python backend", "role")
    assert templates[0]["targets"][0] == {
        "skill": {"skill_id": GIT, "custom_skill_id": None, "label": "Git"},
        "level": "Intermediate",
    }


def test_a_roadmap_made_from_a_goal_template_becomes_the_active_one(
    client: TestClient, today: date
) -> None:
    url = make_roadmap(
        client,
        hours_per_week=10,
        target_date="2027-06-01",
        preferred_format="video",
        target_domain="FinTech",
    )

    roadmap = client.get(url).json()

    assert roadmap == {
        "id": roadmap["id"],
        "goal": "Python backend",
        "goal_type": "role",
        "goal_source": "template",
        "template_id": "python-backend",
        "is_active": True,
        "hours_per_week": 10,
        "target_date": "2027-06-01",
        "preferred_format": "video",
        "target_domain": "fintech",
        "purpose": None,
        "priority_source": "market demand",
        "follow_ups": [],
        "progress": {"done": 0, "total": 0, "percent": 0, "complete": False},
        "updated_at": None,
    }
    assert client.get("/api/v1/profile").json()["active_roadmap_id"] == roadmap["id"]
    # The list plans the path of the active one; until then it had none.
    (listed,) = client.get(ROADMAPS).json()
    assert listed["progress"]["total"] == 7
    assert listed["updated_at"] is not None
    assert listed == client.get(url).json()
    assert {**listed, "progress": roadmap["progress"], "updated_at": None} == roadmap


def test_choosing_a_template_again_reopens_its_roadmap_with_its_own_answers(
    client: TestClient,
) -> None:
    first = make_roadmap(client, hours_per_week=10)
    client.post(ROADMAPS, json={"template_id": "ai-engineer"})

    again = client.post(ROADMAPS, json={**PYTHON_BACKEND, "hours_per_week": 20})

    assert again.status_code == 200
    assert again.json()["id"] == client.get(first).json()["id"]
    assert (again.json()["is_active"], again.json()["hours_per_week"]) == (True, 10)
    assert [r["is_active"] for r in client.get(ROADMAPS).json()].count(True) == 1


@pytest.mark.parametrize(
    ("answers", "location"),
    [
        ({"hours_per_week": 0}, "body.hours_per_week"),
        ({"hours_per_week": 61}, "body.hours_per_week"),
        ({"target_date": "2026-12-07"}, "body.target_date"),  # today is not in the future
        ({"target_date": "soon"}, "body.target_date"),
        ({"preferred_format": "podcast"}, "body.preferred_format"),
        ({"target_domain": "x" * 41}, "body.target_domain"),
        ({"template_id": "unknown"}, "body.template_id"),
        ({"goal": "typo"}, "body.goal"),
    ],
)
def test_a_refused_answer_names_its_field_and_makes_no_roadmap(
    client: TestClient, today: date, answers: dict[str, object], location: str
) -> None:
    create_developer(client)

    response = client.post(ROADMAPS, json={**PYTHON_BACKEND, **answers})

    assert response.status_code == 422
    assert problem_type(response) == "invalid-request"
    assert [error["location"] for error in response.json()["errors"]] == [location]
    assert client.get(ROADMAPS).json() == []


def test_a_roadmap_that_clashes_with_a_concurrent_change_is_a_conflict(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    create_developer(client)

    def clash(*args: object) -> None:
        raise IntegrityError("insert", {}, Exception("clash"))

    monkeypatch.setattr(Roadmaps, "activate", clash)

    response = client.post(ROADMAPS, json=PYTHON_BACKEND)

    assert response.status_code == 409
    assert problem_type(response) == "roadmaps-changed"


def test_the_gap_lists_missing_and_covered_skills_as_the_page_does(client: TestClient) -> None:
    gap = client.get(f"{make_roadmap(client)}/gap").json()

    assert skill_ids(gap["items"]) == [GIT, API, REST_API, FASTAPI, POSTGRESQL, DOCKER, AI_CODING]
    git, api = gap["items"][:2]
    assert git == {
        "skill": {"skill_id": GIT, "custom_skill_id": None, "label": "Git"},
        "kind": "level up",
        "current_level": "Beginner",
        "target_level": "Intermediate",
        "implied": False,
        "added": False,
        "mandatory": False,
    }
    assert (api["kind"], api["current_level"], api["implied"]) == ("missing", None, True)
    assert gap["items"][-1]["mandatory"] is True
    assert sorted(skill_ids(gap["covered"])) == [PYTHON, SQL]
    assert (gap["excluded"], gap["adjustments"]) == ([], [])


def test_the_gap_shows_the_developers_own_adjustments(client: TestClient) -> None:
    url = make_roadmap(client)
    page = url.removeprefix("/api/v1")
    client.post(f"{page}/exclusions", data={"skill_id": str(DOCKER)})
    client.post(f"{page}/additions", data={"name": "Rust", "level": "Intermediate"})

    gap = client.get(f"{url}/gap").json()

    assert DOCKER not in skill_ids(gap["items"])
    assert [skill["skill_id"] for skill in gap["excluded"]] == [DOCKER]
    (rust,) = [item for item in gap["items"] if item["skill"]["label"] == "Rust"]
    assert rust["added"] is True
    assert [(a["kind"], a["skill"]["label"], a["level"]) for a in gap["adjustments"]] == [
        ("exclude", "Docker", None),
        ("add", "Rust", "Intermediate"),
    ]


def test_the_path_lists_the_steps_in_order_and_says_what_comes_next(
    client: TestClient, today: date
) -> None:
    path = client.get(f"{make_roadmap(client, hours_per_week=10)}/path").json()

    assert path["version"] == 1
    assert path["changes"] == []
    assert path["progress"] == {"done": 0, "total": 7, "percent": 0, "complete": False}
    assert skill_ids(path["steps"]) == [
        GIT,
        API,
        REST_API,
        FASTAPI,
        POSTGRESQL,
        DOCKER,
        AI_CODING,
    ]
    assert [step["position"] for step in path["steps"]] == [1, 2, 3, 4, 5, 6, 7]
    git = path["steps"][0]
    assert path["next_step_id"] == git["id"]
    assert git["status"] == "pending"
    assert (git["current_level"], git["target_level"]) == ("Beginner", "Intermediate")
    assert (git["estimate_hours"], git["estimate_weeks"]) == (20, 2)
    assert git["why_now"] == "Highest priority for your goal"
    assert git["resources"][0]["url"].startswith("https://")
    assert (git["text_source"], git["resources_source"]) == ("pending", "pending")
    for text in ("objective", "checkpoint", "ai_pairing_tip"):
        assert git[text]
    # 20 (Git) + 10 (API) + 3 x 30 + 10 (Docker) + 10 (AI) = 140 hours at 10 a week
    assert path["forecast"] == {"weeks": 14, "finish_date": "2027-03-15", "on_track": None}
    assert path["learning_deadline"] is None
    assert path["ai_unavailable"] is None
    assert path["created_at"].endswith("Z")


def test_the_forecast_says_whether_the_path_meets_its_deadline(
    client: TestClient, today: date
) -> None:
    url = make_roadmap(client, hours_per_week=10, target_date="2027-01-01")

    path = client.get(f"{url}/path").json()

    assert path["learning_deadline"] == "2027-01-01"
    assert path["forecast"]["on_track"] is False


def test_completing_a_step_answers_with_the_new_path_and_what_changed(client: TestClient) -> None:
    url = make_roadmap(client)
    first = client.get(f"{url}/path").json()

    done = client.post(f"{url}/steps/{first['next_step_id']}/completion")

    assert done.status_code == 200
    path = done.json()
    assert path["version"] == 2
    assert path["progress"] == {"done": 1, "total": 7, "percent": 14, "complete": False}
    assert (path["steps"][0]["status"], path["next_step_id"]) == (
        "done_self_reported",
        path["steps"][1]["id"],
    )
    assert path["changes"][0] == {
        "skill": {"skill_id": GIT, "custom_skill_id": None, "label": "Git"},
        "kind": "kept",
        "target_level": "Intermediate",
        "reason": "completed",
    }
    assert client.get(f"{url}/path").json() == path
    levels = {
        s["skill"]["skill_id"]: s["level"] for s in client.get("/api/v1/profile").json()["skills"]
    }
    assert levels[GIT] == "Intermediate"
    assert client.get(url).json()["progress"]["done"] == 1


def test_a_step_done_already_or_of_an_earlier_version_is_a_conflict(client: TestClient) -> None:
    url = make_roadmap(client)
    git, api = client.get(f"{url}/path").json()["steps"][:2]
    client.post(f"{url}/steps/{git['id']}/completion")

    again = client.post(f"{url}/steps/{git['id']}/completion")
    stale = client.post(f"{url}/steps/{api['id']}/completion")

    assert (again.status_code, problem_type(again)) == (409, "step-already-done")
    assert (stale.status_code, problem_type(stale)) == (409, "stale-step")
    assert client.get(f"{url}/path").json()["version"] == 2


def test_completing_every_step_completes_the_path(client: TestClient) -> None:
    url = make_roadmap(client)
    path = client.get(f"{url}/path").json()

    while path["next_step_id"] is not None:
        path = client.post(f"{url}/steps/{path['next_step_id']}/completion").json()

    assert path["progress"] == {"done": 7, "total": 7, "percent": 100, "complete": True}


def test_a_profile_change_says_which_steps_were_dropped_and_why(client: TestClient) -> None:
    url = make_roadmap(client)
    client.get(f"{url}/path")

    client.post("/api/v1/profile/skills", json={"skill_id": DOCKER, "level": "Expert", "years": 5})

    path = client.get(f"{url}/path").json()
    assert path["version"] == 2
    (dropped,) = [change for change in path["changes"] if change["kind"] == "dropped"]
    assert dropped["skill"]["skill_id"] == DOCKER
    assert dropped["reason"] == "already at target level in your profile"


def test_an_earlier_path_version_stays_readable(client: TestClient) -> None:
    url = make_roadmap(client)
    first = client.get(f"{url}/path").json()
    client.post(f"{url}/steps/{first['next_step_id']}/completion")

    earlier = client.get(f"{url}/path/versions/1")
    unknown = client.get(f"{url}/path/versions/9")

    assert earlier.status_code == 200
    assert earlier.json() == {key: first[key] for key in earlier.json()}
    assert earlier.json()["steps"][0]["status"] == "pending"
    assert (unknown.status_code, problem_type(unknown)) == (404, "not-found")


def test_a_goal_the_ai_could_not_read_says_so_on_its_path(client: TestClient) -> None:
    create_developer(client)
    use_chat_models(client, FakeChatModel(error=server_error()))
    client.post("/roadmaps/free-text", data={"goal_text": "Build a python api"})
    (roadmap,) = client.get(ROADMAPS).json()

    path = client.get(f"{ROADMAPS}/{roadmap['id']}/path").json()

    assert roadmap["goal_source"] == "fallback"
    assert path["ai_unavailable"]["reason"]
    assert "raw provider text" not in path["ai_unavailable"]["reason"]


def test_a_step_is_not_found_under_another_roadmap_of_the_same_developer(
    client: TestClient,
) -> None:
    url = make_roadmap(client)
    path = client.get(f"{url}/path").json()
    other = client.post(ROADMAPS, json={"template_id": "ai-engineer"}).headers["location"]

    response = client.post(f"{other}/steps/{path['next_step_id']}/completion")

    assert (response.status_code, problem_type(response)) == (404, "not-found")
    assert client.get(f"{url}/path").json() == path


def test_another_developers_roadmap_is_not_found_and_stays_as_it_is(client: TestClient) -> None:
    url = make_roadmap(client)
    path = client.get(f"{url}/path").json()
    step = f"{url}/steps/{path['next_step_id']}/completion"
    create_developer(client, "Grace Example", "grace@example.com")
    own = client.post(ROADMAPS, json=PYTHON_BACKEND).headers["location"]

    refused = [
        client.get(url),
        client.get(f"{url}/gap"),
        client.get(f"{url}/path"),
        client.get(f"{url}/path/versions/1"),
        client.post(step),
        client.post(f"{own}/steps/{path['next_step_id']}/completion"),  # theirs, by our roadmap
    ]

    for response in refused:
        assert (response.status_code, problem_type(response)) == (404, "not-found")
    assert [f"{ROADMAPS}/{r['id']}" for r in client.get(ROADMAPS).json()] == [own]
    client.post("/developers/1/select")
    assert client.get(f"{url}/path").json() == path
