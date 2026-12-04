"""Capability 2 — gap analysis, through the HTTP seam (TestClient + temporary SQLite)."""

import json
import re
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.domain.goal_templates import GoalTemplateError
from app.main import create_app
from tests.acceptance.test_cap_profile import add_custom_skill, add_graph_skill, create_developer


def test_the_app_does_not_start_with_an_invalid_goal_template(
    settings: Settings, tmp_path: Path
) -> None:
    broken = tmp_path / "goal_templates.json"
    target = {"skill_id": 999_999, "level": "Beginner", "priority": 1}
    broken.write_text(
        json.dumps([{"id": "x", "name": "X", "keywords": ["x"], "targets": [target]}])
    )
    app = create_app(settings.model_copy(update={"goal_templates_path": broken}))

    with pytest.raises(GoalTemplateError, match="999999"), TestClient(app):
        pass


TEMPLATE_IDS = [
    "python-backend",
    "react-frontend",
    "devops-engineer",
    "ai-engineer",
    "flutter-mobile",
    "data-engineer",
]


def test_without_a_roadmap_the_profile_offers_every_goal_template(client: TestClient) -> None:
    create_developer(client)

    page = client.get("/profile").text

    assert 'action="/roadmaps"' in page
    for template_id in TEMPLATE_IDS:
        assert f'name="template_id" value="{template_id}"' in page
    assert "Python backend" in page


GIT, PYTHON, SQL, API, REST_API, FASTAPI, POSTGRESQL, DOCKER = 233, 75, 92, 221, 377, 430, 14, 13


def rows(page: str, marker: str) -> dict[int | str, dict[str, str]]:
    """The data attributes of every element carrying `marker`, by graph skill id or by
    custom skill name."""
    found: dict[int | str, dict[str, str]] = {}
    for opening in re.findall(r"<[a-z]+ [^>]*>", page):
        if marker in opening:
            attributes = dict(re.findall(r'data-([a-z-]+)="([^"]*)"', opening))
            key = attributes.pop("custom-skill", None) or int(attributes.pop("skill-id"))
            found[key] = attributes
    return found


def gap_item(kind: str, current: str, target: str, role: str = "target") -> dict[str, str]:
    return {"kind": kind, "current": current, "target": target, "role": role}


def choose_template(client: TestClient, template_id: str = "python-backend"):
    return client.post("/roadmaps", data={"template_id": template_id})


def test_choosing_a_template_shows_the_gap_and_the_already_covered_skills(
    client: TestClient,
) -> None:
    create_developer(client)
    add_graph_skill(client, PYTHON, "Advanced", "4")  # above the target: covered
    add_graph_skill(client, SQL, "Intermediate", "2")  # at the target: covered
    add_graph_skill(client, GIT, "Beginner", "1")  # below the target: level up
    add_custom_skill(client, "Rust", "Expert", "3")  # not a target: ignored

    response = choose_template(client, "python-backend")

    assert response.status_code == 200
    assert response.url.path.startswith("/roadmaps/")
    page = response.text
    assert "Python backend" in page
    assert rows(page, "data-gap-item") == {
        GIT: gap_item("level up", "Beginner", "Intermediate"),
        API: gap_item("missing", "none", "Beginner", role="implied"),
        REST_API: gap_item("missing", "none", "Intermediate"),
        FASTAPI: gap_item("missing", "none", "Intermediate"),
        POSTGRESQL: gap_item("missing", "none", "Intermediate"),
        DOCKER: gap_item("missing", "none", "Beginner"),
    }
    assert rows(page, "data-covered-item") == {
        PYTHON: {"current": "Advanced", "target": "Intermediate", "role": "target"},
        SQL: {"current": "Intermediate", "target": "Intermediate", "role": "target"},
    }
    assert "API › REST API" in page  # skills are named with their parent path


def test_with_a_roadmap_the_profile_links_the_active_roadmap_instead_of_the_templates(
    client: TestClient,
) -> None:
    create_developer(client)
    roadmap_path = choose_template(client, "ai-engineer").url.path

    page = client.get("/profile").text

    assert 'name="template_id"' not in page
    assert f'href="{roadmap_path}"' in page
    assert "Active roadmap" in page
    assert "AI engineer" in page


def test_choosing_a_second_template_is_refused_until_multiple_roadmaps_exist(
    client: TestClient,
) -> None:
    create_developer(client)
    first = choose_template(client, "ai-engineer").url.path

    response = choose_template(client, "data-engineer")

    assert response.status_code == 409
    assert f'href="{first}"' in client.get("/profile").text


def test_an_unknown_goal_template_is_refused(client: TestClient) -> None:
    create_developer(client)

    assert choose_template(client, "astronaut").status_code == 404
    assert client.post("/roadmaps", data={}).status_code == 422  # no template chosen
    assert 'name="template_id"' in client.get("/profile").text


def test_a_developer_cannot_see_another_developers_roadmap(client: TestClient) -> None:
    create_developer(client, "Ada Example", "ada@example.com")
    adas_roadmap = choose_template(client).url.path
    client.cookies.clear()
    create_developer(client, "Bo Example", "bo@example.com")

    assert client.get(adas_roadmap).status_code == 404
    assert 'name="template_id"' in client.get("/profile").text  # Bo has no roadmap yet
    client.cookies.clear()
    assert client.get(adas_roadmap, follow_redirects=False).headers["location"] == "/"


HTMX = {"HX-Request": "true"}


def open_roadmap(client: TestClient, template_id: str = "python-backend") -> str:
    create_developer(client)
    return choose_template(client, template_id).url.path


def test_excluding_a_gap_item_moves_it_to_the_excluded_list_and_persists(
    client: TestClient,
) -> None:
    roadmap = open_roadmap(client)

    response = client.post(f"{roadmap}/exclusions", data={"skill_id": DOCKER}, headers=HTMX)

    assert response.status_code == 200
    assert 'id="gap-view"' in response.text
    assert "<html" not in response.text  # a partial, swapped in place
    for page in (response.text, client.get(roadmap).text):
        assert DOCKER not in rows(page, "data-gap-item")
        assert DOCKER in rows(page, "data-excluded-item")
        assert FASTAPI in rows(page, "data-gap-item")
