"""JSON API: what the website's roadmap page shows beyond the gap and the path (#300)."""

import re
from collections.abc import Callable
from datetime import date
from typing import Any

import pytest
from fastapi.testclient import TestClient

import app.roadmaps as roadmaps_module
from app.domain.gap import Gap
from tests.acceptance.test_ai_call_limits import working
from tests.acceptance.test_api_roadmaps import PYTHON_BACKEND, ROADMAPS, make_roadmap, problem_type
from tests.acceptance.test_cap_gap import DOCKER, GIT
from tests.acceptance.test_cap_profile import create_developer
from tests.conftest import FakeChatModel, server_error, use_chat_models

RUNWAY = "/api/v1/profile/runway"


def test_the_gap_names_the_target_skills_of_the_goal(client: TestClient) -> None:
    url = make_roadmap(client)
    client.post(f"{url}/gap/exclusions", json={"skill_id": DOCKER})

    targets = client.get(f"{url}/gap").json()["targets"]

    assert targets[0] == {
        "skill": {"skill_id": GIT, "custom_skill_id": None, "label": "Git"},
        "level": "Intermediate",
    }
    # The goal's own: what the developer left out is there, the parents and the baseline are not.
    labels = [target["skill"]["label"] for target in targets]
    assert "Docker" in labels
    assert "AI-assisted coding" not in labels


def test_a_goal_matched_to_a_template_names_the_skills_it_was_given(client: TestClient) -> None:
    create_developer(client)
    use_chat_models(client, FakeChatModel(error=server_error()))
    roadmap = client.post(f"{ROADMAPS}/free-text", json={"goal": "Build a python api"}).json()
    templates = {t["id"]: t for t in client.get("/api/v1/goal-templates").json()}

    targets = client.get(f"{ROADMAPS}/{roadmap['id']}/gap").json()["targets"]

    assert roadmap["goal_source"] == "fallback"
    assert targets == templates[roadmap["template_id"]]["targets"]


def test_an_add_that_counts_at_a_lower_level_is_marked(client: TestClient) -> None:
    url = make_roadmap(client)
    client.post(f"{url}/gap/additions", json={"name": "AI-assisted coding", "level": "Advanced"})

    gap = client.post(f"{url}/gap/additions", json={"name": "Rust", "level": "Advanced"}).json()

    assert [(a["skill"]["label"], a["level"], a["capped"]) for a in gap["adjustments"]] == [
        ("AI-assisted coding", "Advanced", True),
        ("Rust", "Advanced", False),
    ]
    assert [item["target_level"] for item in gap["items"] if item["mandatory"]] == ["Beginner"]


def test_without_a_runway_the_deadline_is_the_target_date(client: TestClient, today: date) -> None:
    url = make_roadmap(client, hours_per_week=10, target_date="2027-01-01")

    deadline = client.get(f"{url}/deadline").json()

    assert deadline == {
        "learning_deadline": "2027-01-01",
        "buffer": None,
        "runway": None,
        "learning_over": False,
        "late_step_ids": [],
        "shortfall": None,
    }


def test_with_a_runway_the_deadline_says_which_steps_are_late_and_what_would_help(
    client: TestClient, today: date
) -> None:
    url = make_roadmap(client, hours_per_week=10)
    client.put(RUNWAY, json={"duration": "18 weeks"})  # 10 weeks to learn, 8 to find a job

    deadline = client.get(f"{url}/deadline").json()

    steps = client.get(f"{url}/path").json()["steps"]
    assert deadline["learning_deadline"] == "2027-02-15"
    assert deadline["runway"] == client.get(RUNWAY).json()
    assert deadline["buffer"] == client.get(f"{url}/buffer").json()
    # 20 + 10 + 30 + 30 hours fit in 10 weeks of 10. The other three steps are 50 hours, and
    # still 30 at one level less: 140 hours need 14 a week, 120 do not fit either.
    assert deadline["late_step_ids"] == [step["id"] for step in steps[4:]]
    assert deadline["shortfall"] == {"hours_per_week": 14, "lower_level_fits": False}


def test_the_deadline_knows_when_only_the_buffer_is_left(client: TestClient, today: date) -> None:
    url = make_roadmap(client)
    client.put(RUNWAY, json={"duration": "4 weeks"})

    deadline = client.get(f"{url}/deadline").json()

    assert (deadline["learning_deadline"], deadline["learning_over"]) == ("2026-11-09", True)
    assert deadline["shortfall"] == {"hours_per_week": None, "lower_level_fits": False}


def test_another_developers_deadline_is_not_found(client: TestClient) -> None:
    url = make_roadmap(client)
    create_developer(client, "Grace Example", "grace@example.com")

    response = client.get(f"{url}/deadline")

    assert (response.status_code, problem_type(response)) == (404, "not-found")


def test_the_runway_stays_out_of_the_path_that_assistants_read(client: TestClient) -> None:
    url = make_roadmap(client)
    client.put(RUNWAY, json={"duration": "18 weeks"})

    assert "runway" not in client.get(f"{url}/path").text


def test_the_header_follows_a_gap_change_even_when_read_before_the_path(
    client: TestClient, today: date
) -> None:
    """The website reads both again at the same time after a change (#208)."""
    url = make_roadmap(client, hours_per_week=10)
    client.put(RUNWAY, json={"duration": "20 weeks"})  # 12 to learn; the path needs 14
    client.get(f"{url}/path")
    assert client.get("/api/v1/header").json()["deadline"]["on_track"] is False

    client.post(f"{url}/gap/exclusions", json={"skill_id": GIT})

    assert client.get("/api/v1/header").json()["deadline"]["on_track"] is True


def test_the_header_plans_a_path_that_was_never_read(client: TestClient, today: date) -> None:
    create_developer(client)
    client.put(RUNWAY, json={"duration": "10 weeks"})
    client.post(ROADMAPS, json={**PYTHON_BACKEND, "hours_per_week": 1})

    assert client.get("/api/v1/header").json()["deadline"]["on_track"] is False


def test_opening_the_page_of_a_roadmap_in_the_background_plans_its_first_path(
    client: TestClient,
) -> None:
    url = make_roadmap(client)
    client.post(ROADMAPS, json={**PYTHON_BACKEND, "template_id": "data-engineer"})
    assert listed(client)[url]["total"] == 0  # not the active one: planned when it is opened

    steps = client.get(f"{url}/path").json()["steps"]

    assert listed(client)[url]["total"] == len(steps) > 0


def listed(client: TestClient) -> dict[str, dict[str, Any]]:
    """The progress of each roadmap in the list, by its URL."""
    return {f"{ROADMAPS}/{row['id']}": row["progress"] for row in client.get(ROADMAPS).json()}


def mapped(client: TestClient) -> int:
    """How many steps the skill map leads to."""
    found = client.get("/api/v1/skill-map").json()
    skills, steps = [*found["trees"], *found["custom_skills"]], 0
    while skills:
        skill = skills.pop()
        skills.extend(skill.get("children", []))
        steps += skill["step"] is not None
    return steps


@pytest.mark.parametrize("change", ["never planned", "gap", "profile"])
@pytest.mark.parametrize(
    "steps_of",
    [
        lambda client, url: listed(client)[url]["total"],
        lambda client, url: mapped(client),
        lambda client, url: client.get("/skill-map").text.count("#step-"),
        lambda client, url: int(
            re.findall(r"0 / (\d+) steps done", client.get("/profile").text)[0]
        ),
    ],
    ids=["list", "skill map", "skill map page", "list on the page"],
)
def test_the_list_and_the_skill_map_are_current_even_when_read_before_the_path(
    client: TestClient, change: str, steps_of: Callable[[TestClient, str], int]
) -> None:
    url = make_roadmap(client)
    model, search = working(client)
    if change != "never planned":
        assert len(client.get(f"{url}/path").json()["steps"]) == 7
    if change == "gap":
        client.post(f"{url}/gap/exclusions", json={"skill_id": DOCKER})
    if change == "profile":
        docker = {"skill_id": DOCKER, "level": "Expert", "years": 9}
        assert client.post("/api/v1/profile/skills", json=docker).status_code == 201

    steps = steps_of(client, url)

    assert steps == len(client.get(f"{url}/path").json()["steps"])
    assert (model.received, search.queries) == ([], [])


def add_rust_after_the_next_gap(
    client: TestClient, url: str, monkeypatch: pytest.MonkeyPatch
) -> list[int]:
    """Once a request has computed its gap, and before it plans with it, another one adds Rust
    and reads the path. The status codes of the other one's requests."""
    answers: list[int] = []
    computed = roadmaps_module.compute_gap

    def compute_gap_then_wait(*args: Any, **kwargs: Any) -> Gap:
        gap = computed(*args, **kwargs)
        monkeypatch.setattr(roadmaps_module, "compute_gap", computed)
        if not answers:
            added = client.post(f"{url}/gap/additions", json={"name": "Rust", "level": "Beginner"})
            answers.extend([added.status_code, client.get(f"{url}/path").status_code])
        return gap

    monkeypatch.setattr(roadmaps_module, "compute_gap", compute_gap_then_wait)
    return answers


@pytest.mark.parametrize("planned", [True, False], ids=["planned", "never planned"])
@pytest.mark.parametrize("read", ["/api/v1/header", "{api}/path", "{api}/deadline", "{page}"])
def test_a_read_during_a_gap_change_never_undoes_it(
    client: TestClient, monkeypatch: pytest.MonkeyPatch, read: str, planned: bool
) -> None:
    url = make_roadmap(client)
    if planned:
        client.get(f"{url}/path")
    page = url.removeprefix("/api/v1")
    answers = add_rust_after_the_next_gap(client, url, monkeypatch)

    assert client.get(read.format(api=url, page=page)).status_code == 200

    assert answers == [200, 200]
    path = client.get(f"{url}/path").json()
    assert path["version"] == (2 if planned else 1)
    assert "Rust" in [step["skill"]["label"] for step in path["steps"]]
