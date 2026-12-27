"""JSON API, the skill map (#299), through the HTTP seam (TestClient + temporary SQLite)."""

from collections.abc import Iterator
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient

from app.domain.skill_graph import load_skill_graph
from tests.acceptance.test_cap_gap import GIT, PYTHON
from tests.acceptance.test_cap_path import open_python_backend
from tests.acceptance.test_cap_profile import create_developer
from tests.acceptance.test_cap_progress import complete

SKILL_MAP = "/api/v1/skill-map"


def nodes(trees: list[dict[str, Any]]) -> Iterator[dict[str, Any]]:
    for node in trees:
        yield node
        yield from nodes(node["children"])


def without_children(node: dict[str, Any]) -> dict[str, Any]:
    return {key: value for key, value in node.items() if key != "children"}


def test_the_map_says_where_the_developer_stands_on_each_skill(client: TestClient) -> None:
    roadmap = open_python_backend(client)  # knows Python, SQL, some Git, and Rust
    complete(client, client.get(roadmap).text, 1)  # Git: Beginner → Intermediate

    response = client.get(SKILL_MAP)

    assert response.status_code == 200
    found = response.json()
    assert found["active_roadmap"] == {
        "id": int(roadmap.rsplit("/", 1)[1]),
        "goal": "Python backend",
    }
    assert found["counts"] == {"known": 3, "to_learn": 6, "done": 1}
    marks = {node["skill_id"]: without_children(node) for node in nodes(found["trees"])}
    assert marks[PYTHON] == {
        "skill_id": PYTHON,
        "name": "Python",
        "state": "known",
        "level": "Advanced",
        "target_level": None,
        "step": None,
    }
    assert marks[GIT] == {
        "skill_id": GIT,
        "name": "Git",
        "state": "done",
        "level": "Intermediate",
        "target_level": "Intermediate",
        "step": 1,
    }
    rust = next(mark for mark in found["custom_skills"] if mark["skill"]["label"] == "Rust")
    assert (rust["state"], rust["level"], rust["step"]) == ("known", "Expert", None)


def test_the_map_holds_every_graph_skill_once_with_the_untouched_trees_apart(
    client: TestClient,
) -> None:
    open_python_backend(client)

    found = client.get(SKILL_MAP).json()

    shown, rest = list(nodes(found["trees"])), list(nodes(found["rest"]))
    graph = load_skill_graph(Path("skills.json"))
    assert sorted(node["skill_id"] for node in shown + rest) == sorted(s.id for s in graph)
    assert {node["state"] for node in rest} == {"not needed"}
    assert all({n["state"] for n in nodes([root])} != {"not needed"} for root in found["trees"])


def test_a_new_developer_has_an_empty_map_and_reading_it_changes_nothing(
    client: TestClient,
) -> None:
    create_developer(client)

    found = client.get(SKILL_MAP).json()

    assert found["active_roadmap"] is None
    assert found["counts"] == {"known": 0, "to_learn": 0, "done": 0}
    assert found["trees"] == found["custom_skills"] == []
    assert client.get(SKILL_MAP).json() == found


def test_the_known_domains_can_be_suggested(client: TestClient) -> None:
    create_developer(client)

    domains = client.get("/api/v1/known-domains").json()

    assert {"fintech", "healthtech"} <= set(domains)
