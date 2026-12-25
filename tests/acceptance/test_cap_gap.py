"""Capability 2 — gap analysis, through the HTTP seam (TestClient + temporary SQLite)."""

import json
import re
from datetime import date
from pathlib import Path
from typing import cast

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlmodel import Session, select

from app.config import Settings
from app.domain import gap
from app.domain.gap import CustomSkillRef
from app.domain.goal_templates import GoalTemplateError
from app.domain.market import PostSkill, PostSkills, Requirement
from app.domain.skill_graph import skill_name_key
from app.main import create_app
from app.models import CustomSkill, GapAdjustment, PathVersion, Roadmap, RoadmapTarget
from tests.acceptance.test_cap_profile import add_custom_skill, add_graph_skill, create_developer
from tests.conftest import (
    FakeChatModel,
    FakeMarketSearch,
    FakePostReader,
    demand_readings,
    job_post_results,
    opening_tags,
    server_error,
    timeout_error,
    use_chat_models,
    use_market_search,
)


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

    assert 'action="/roadmaps/questions"' in page
    for template_id in TEMPLATE_IDS:
        assert f'name="template_id" value="{template_id}"' in page
    assert "Python backend" in page


AI_CODING = "AI-assisted coding"  # the baseline skill, a custom skill in every gap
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
        AI_CODING: gap_item("missing", "none", "Beginner"),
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


def add_to_gap(client: TestClient, roadmap: str, name: str, level: str = "Beginner"):
    return client.post(f"{roadmap}/additions", data={"name": name, "level": level}, headers=HTMX)


def test_adding_a_custom_skill_puts_it_in_the_gap_as_missing_and_persists(
    client: TestClient,
) -> None:
    roadmap = open_roadmap(client)

    response = add_to_gap(client, roadmap, "Rust", "Beginner")

    assert response.status_code == 200
    for page in (response.text, client.get(roadmap).text):
        assert rows(page, "data-gap-item")["Rust"] == gap_item("missing", "none", "Beginner")


NEXT_JS, NODE_JS, JAVASCRIPT = 113, 33, 7


def test_adding_a_name_from_the_skill_graph_adds_that_skill_with_its_implied_parents(
    client: TestClient,
) -> None:
    roadmap = open_roadmap(client)

    page = add_to_gap(client, roadmap, " next.JS ", "Advanced").text

    gap = rows(page, "data-gap-item")
    assert gap[NEXT_JS] == gap_item("missing", "none", "Advanced")
    assert gap[NODE_JS] == gap_item("missing", "none", "Beginner", role="implied")
    assert gap[JAVASCRIPT] == gap_item("missing", "none", "Beginner", role="implied")
    assert not any(isinstance(key, str) and key != AI_CODING for key in gap)  # none made


@pytest.mark.parametrize(
    ("name", "level", "message"),
    [
        ("Rust", "Guru", "Choose a target level: Beginner, Intermediate, Advanced or Expert."),
        ("Rust", "", "Choose a target level: Beginner, Intermediate, Advanced or Expert."),
        ("  ", "Beginner", "Enter the name of the skill to add."),
        ("x" * 61, "Beginner", "A skill name has at most 60 characters."),
    ],
    ids=["unknown-level", "no-level", "no-name", "long-name"],
)
def test_an_invalid_addition_is_refused_with_a_message_and_not_stored(
    client: TestClient, name: str, level: str, message: str
) -> None:
    roadmap = open_roadmap(client)
    before = rows(client.get(roadmap).text, "data-gap-item")

    response = add_to_gap(client, roadmap, name, level)

    assert response.status_code == 422
    assert 'id="gap-view"' in response.text
    assert message in response.text
    assert rows(client.get(roadmap).text, "data-gap-item") == before


def undo_url(page: str, kind: str, skill: int | str) -> str:
    """The undo link of the adjustment of `kind` on `skill` in "Your adjustments"."""
    adjustments = rows(page, "data-adjustment")
    (url,) = [a["undo"] for key, a in adjustments.items() if key == skill and a["kind"] == kind]
    return url


def test_undoing_adjustments_restores_the_previous_gap_and_persists(client: TestClient) -> None:
    roadmap = open_roadmap(client)
    initial = rows(client.get(roadmap).text, "data-gap-item")
    client.post(f"{roadmap}/exclusions", data={"skill_id": DOCKER}, headers=HTMX)
    page = add_to_gap(client, roadmap, "Rust").text
    assert set(rows(page, "data-adjustment")) == {DOCKER, "Rust"}

    page = client.post(undo_url(page, "exclude", DOCKER), headers=HTMX).text
    assert rows(page, "data-gap-item") == initial | {
        "Rust": gap_item("missing", "none", "Beginner")
    }
    response = client.post(undo_url(page, "add", "Rust"), headers=HTMX)

    assert 'id="gap-view"' in response.text
    for page in (response.text, client.get(roadmap).text):
        assert rows(page, "data-gap-item") == initial
        assert rows(page, "data-excluded-item") == {}
        assert rows(page, "data-adjustment") == {}


def adjustment_entries(page: str) -> list[str]:
    """Each "Your adjustments" entry as its text, in page order."""
    entries = re.findall(r"<li data-adjustment.*?<span>(.*?)</span>", page, re.DOTALL)
    return [re.sub(r"<[^>]+>", "", entry) for entry in entries]


def test_your_adjustments_lists_one_entry_per_skill_with_its_net_effect(
    client: TestClient,
) -> None:
    roadmap = open_roadmap(client)
    add_to_gap(client, roadmap, "Docker", "Intermediate")

    response = client.post(f"{roadmap}/exclusions", data={"skill_id": DOCKER}, headers=HTMX)

    for page in (response.text, client.get(roadmap).text):
        assert adjustment_entries(page) == ["Excluded Docker"]


def test_undoing_a_skills_entry_goes_back_to_its_adjustment_before(client: TestClient) -> None:
    roadmap = open_roadmap(client)
    add_to_gap(client, roadmap, "Docker", "Intermediate")
    page = client.post(f"{roadmap}/exclusions", data={"skill_id": DOCKER}, headers=HTMX).text

    page = client.post(undo_url(page, "exclude", DOCKER), headers=HTMX).text

    assert adjustment_entries(page) == ["Added Docker at Intermediate"]
    assert rows(page, "data-gap-item")[DOCKER] == gap_item("missing", "none", "Intermediate")
    page = client.post(undo_url(page, "add", DOCKER), headers=HTMX).text
    assert adjustment_entries(page) == []
    assert rows(page, "data-gap-item")[DOCKER] == gap_item("missing", "none", "Beginner")


def test_adding_a_skill_again_lists_only_its_latest_level(client: TestClient) -> None:
    roadmap = open_roadmap(client)
    add_to_gap(client, roadmap, "Docker", "Intermediate")

    page = add_to_gap(client, roadmap, "Docker", "Advanced").text

    assert adjustment_entries(page) == ["Added Docker at Advanced"]
    assert rows(page, "data-gap-item")[DOCKER] == gap_item("missing", "none", "Advanced")


def test_an_added_custom_skill_can_be_excluded_too(client: TestClient) -> None:
    roadmap = open_roadmap(client)
    page = add_to_gap(client, roadmap, "Rust").text
    # The baseline's button comes first; Rust, added after it, is the last custom skill.
    custom_skill_id = re.findall(r'name="custom_skill_id" value="(\d+)"', page)[-1]

    page = client.post(
        f"{roadmap}/exclusions", data={"custom_skill_id": custom_skill_id}, headers=HTMX
    ).text

    assert "Rust" not in rows(page, "data-gap-item")
    assert "Rust" in rows(page, "data-excluded-item")


@pytest.mark.parametrize(
    "data",
    [
        {"skill_id": "999999"},
        {"custom_skill_id": "999999"},
        {},
        {"skill_id": "x"},
        {"custom_skill_id": "²"},  # a Unicode digit, but no integer
    ],
    ids=["unknown-graph-skill", "unknown-custom-skill", "no-skill", "not-an-id", "superscript"],
)
def test_excluding_an_unknown_skill_is_refused_and_not_stored(
    client: TestClient, data: dict[str, str]
) -> None:
    roadmap = open_roadmap(client)

    response = client.post(f"{roadmap}/exclusions", data=data, headers=HTMX)

    assert response.status_code == 422
    assert "That skill is not in this gap" in response.text
    assert rows(client.get(roadmap).text, "data-adjustment") == {}


def add_inactive_roadmap(client: TestClient, active_roadmap: str) -> str:
    """A second roadmap of the same developer and goal, stored directly: the routes
    reopen a goal's roadmap rather than make a second one."""
    app = cast(FastAPI, client.app)
    with Session(app.state.engine) as session:
        active = session.get(Roadmap, int(active_roadmap.rsplit("/", 1)[1]))
        assert active is not None
        targets = [
            RoadmapTarget(skill_id=t.skill_id, level=t.level, priority=t.priority)
            for t in active.targets
        ]
        other = Roadmap(
            developer_id=active.developer_id,
            goal_type=active.goal_type,
            goal_text=active.goal_text,
            is_active=False,
            targets=targets,
        )
        session.add(other)
        session.commit()
        return f"/roadmaps/{other.id}"


def test_adjustments_belong_to_one_roadmap_and_leave_the_others_unaffected(
    client: TestClient,
) -> None:
    roadmap = open_roadmap(client)
    other = add_inactive_roadmap(client, roadmap)
    client.post(f"{roadmap}/exclusions", data={"skill_id": DOCKER}, headers=HTMX)
    page = add_to_gap(client, roadmap, "Rust").text

    other_page = client.get(other).text
    assert DOCKER in rows(other_page, "data-gap-item")
    assert "Rust" not in rows(other_page, "data-gap-item")
    assert rows(other_page, "data-adjustment") == {}

    undo_from_other = undo_url(page, "exclude", DOCKER).replace(roadmap, other)
    assert client.post(undo_from_other, headers=HTMX).status_code == 404
    assert DOCKER in rows(client.get(roadmap).text, "data-excluded-item")


def test_another_developer_cannot_adjust_a_roadmap(client: TestClient) -> None:
    roadmap = open_roadmap(client)
    page = add_to_gap(client, roadmap, "Rust").text
    client.cookies.clear()
    create_developer(client, "Bo Example", "bo@example.com")

    assert client.post(f"{roadmap}/exclusions", data={"skill_id": DOCKER}).status_code == 404
    assert add_to_gap(client, roadmap, "Elixir").status_code == 404
    assert client.post(undo_url(page, "add", "Rust")).status_code == 404


def test_the_gap_respects_every_adjustment_after_a_profile_change(client: TestClient) -> None:
    """The issue's walk-through: exclude Docker, add Rust, undo, change the profile."""
    roadmap = open_roadmap(client)
    initial = rows(client.get(roadmap).text, "data-gap-item")

    page = client.post(f"{roadmap}/exclusions", data={"skill_id": DOCKER}, headers=HTMX).text
    assert DOCKER not in rows(page, "data-gap-item")
    assert DOCKER in rows(page, "data-excluded-item")
    after_exclusion = rows(page, "data-gap-item")

    page = add_to_gap(client, roadmap, "Rust", "Beginner").text
    assert rows(page, "data-gap-item")["Rust"] == gap_item("missing", "none", "Beginner")

    page = client.post(undo_url(page, "add", "Rust"), headers=HTMX).text
    assert rows(page, "data-gap-item") == after_exclusion

    add_graph_skill(client, FASTAPI, "Expert", "3")  # the profile changes
    add_custom_skill(client, "Rust", "Expert", "3")
    page = client.get(roadmap).text
    assert DOCKER not in rows(page, "data-gap-item") | rows(page, "data-covered-item")
    assert DOCKER in rows(page, "data-excluded-item")
    assert FASTAPI in rows(page, "data-covered-item")
    assert set(rows(page, "data-gap-item")) == set(initial) - {DOCKER, FASTAPI}


def test_adding_a_custom_skill_the_profile_already_covers_keeps_the_adjustment(
    client: TestClient,
) -> None:
    roadmap = open_roadmap(client)
    add_custom_skill(client, "Rust", "Advanced", "2")

    page = add_to_gap(client, roadmap, "rust", "Intermediate").text

    assert "Rust" not in rows(page, "data-gap-item")
    assert rows(page, "data-covered-item")["Rust"] == {
        "current": "Advanced",
        "target": "Intermediate",
        "role": "target",
    }
    assert rows(page, "data-adjustment")["Rust"]["kind"] == "add"


def test_adding_the_same_custom_skill_in_another_case_reuses_it(client: TestClient) -> None:
    roadmap = open_roadmap(client)
    add_to_gap(client, roadmap, "Ärlang", "Beginner")

    page = add_to_gap(client, roadmap, "ärlang", "Advanced").text

    custom = {
        key: item
        for key, item in rows(page, "data-gap-item").items()
        if isinstance(key, str) and key != AI_CODING
    }
    assert custom == {"Ärlang": gap_item("missing", "none", "Advanced")}


def baseline_id(client: TestClient) -> int:
    """The stored id of the baseline custom skill."""
    app = cast(FastAPI, client.app)
    with Session(app.state.engine) as session:
        custom_skill_id = session.exec(
            select(CustomSkill.id).where(CustomSkill.name_key == skill_name_key(AI_CODING))
        ).one()
    assert custom_skill_id is not None  # a stored row
    return custom_skill_id


def baseline_in(page: str) -> dict[str, str] | None:
    return rows(page, "data-gap-item").get(AI_CODING)


def test_every_new_roadmap_gap_has_the_ai_assisted_coding_baseline_at_beginner(
    client: TestClient,
) -> None:
    roadmap = open_roadmap(client)

    assert baseline_in(client.get(roadmap).text) == gap_item("missing", "none", "Beginner")


@pytest.mark.parametrize("level", ["Beginner", "Advanced"])
def test_a_profile_at_beginner_or_above_in_ai_assisted_coding_covers_the_baseline(
    client: TestClient, level: str
) -> None:
    create_developer(client)
    add_custom_skill(client, AI_CODING, level, "1")

    page = choose_template(client).text

    assert baseline_in(page) is None
    assert rows(page, "data-covered-item")[AI_CODING]["target"] == "Beginner"


def test_the_gap_page_offers_no_exclude_for_the_baseline_and_says_it_is_always_part_of_the_path(
    client: TestClient,
) -> None:
    roadmap = open_roadmap(client)

    page = client.get(roadmap).text

    assert "custom_skill_id" not in page  # the baseline is the only custom skill: no button
    assert f'name="skill_id" value="{DOCKER}"' in page  # the other rows keep theirs
    assert "always part of the path" in page


@pytest.mark.parametrize("headers", [HTMX, {}], ids=["htmx", "plain-form"])
def test_excluding_the_baseline_is_refused_and_nothing_is_stored(
    client: TestClient, headers: dict[str, str]
) -> None:
    roadmap = open_roadmap(client)

    response = client.post(
        f"{roadmap}/exclusions", data={"custom_skill_id": str(baseline_id(client))}, headers=headers
    )

    assert response.status_code == 422
    assert "always part of the path" in response.text
    for page in (response.text, client.get(roadmap).text):
        assert baseline_in(page) == gap_item("missing", "none", "Beginner")
        assert rows(page, "data-adjustment") == {}
        assert rows(page, "data-excluded-item") == {}


@pytest.mark.parametrize("headers", [HTMX, {}], ids=["htmx", "plain-form"])
@pytest.mark.parametrize("name", [AI_CODING, "AI-Assisted  CODING"])
@pytest.mark.parametrize("level", ["Intermediate", "Advanced", "Expert"])
def test_adding_the_baseline_above_beginner_keeps_it_at_beginner_and_says_why(
    client: TestClient, headers: dict[str, str], name: str, level: str
) -> None:
    roadmap = open_roadmap(client)

    response = client.post(
        f"{roadmap}/additions", data={"name": name, "level": level}, headers=headers
    )

    for page in (response.text, client.get(roadmap).text):
        assert baseline_in(page) == gap_item("missing", "none", "Beginner")
        assert "capped at Beginner" in page


def test_a_re_plan_keeps_the_baseline_capped_after_an_addition_above_beginner(
    client: TestClient,
) -> None:
    roadmap = open_roadmap(client)
    add_to_gap(client, roadmap, AI_CODING, "Expert")

    client.post(f"{roadmap}/exclusions", data={"skill_id": DOCKER}, headers=HTMX)  # a re-plan
    page = add_to_gap(client, roadmap, "Rust").text

    assert baseline_in(page) == gap_item("missing", "none", "Beginner")


# --- Market suggestions: skills the market asks for outside the goal (#110) --------------------

REDIS, KUBERNETES = 19, 88
MARKET_DEMAND = {"Docker": 21, "Redis": 16, "Kubernetes": 6, "GraphQL": 2}


def market_open_roadmap(
    client: TestClient, today: date, mentions: dict[str, int] | None = None, posts: int = 26
) -> str:
    """A Python backend roadmap with a market snapshot of `posts` fake job posts."""
    roadmap = open_roadmap(client)
    use_market_search(client, FakeMarketSearch(job_post_results(posts, mentions or MARKET_DEMAND)))
    assert client.post(f"{roadmap}/market", headers=HTMX).status_code == 200
    return roadmap


def suggestions(page: str) -> dict[int | str, dict[str, str]]:
    found = rows(page, "data-market-suggestion")
    return {
        skill: {k: v for k, v in row.items() if k != "market-suggestion"}
        for skill, row in found.items()
    }


def test_a_skill_outside_the_goal_asked_for_in_enough_posts_is_suggested_with_count_and_share(
    client: TestClient, today: date
) -> None:
    roadmap = market_open_roadmap(client, today)

    page = client.get(roadmap).text

    assert "in 16 posts · demand 62%" in page  # keyword-counted: whole numbers
    assert suggestions(page) == {
        REDIS: {"count": "16", "percent": "62", "name": "Redis"},
        KUBERNETES: {"count": "6", "percent": "23", "name": "Kubernetes"},
    }  # GraphQL (8%) is too rare; Docker is a target skill already


def test_the_htmx_market_answer_carries_the_suggestions_in_its_market_panel(
    client: TestClient, today: date
) -> None:
    roadmap = open_roadmap(client)
    use_market_search(client, FakeMarketSearch(job_post_results(26, MARKET_DEMAND)))

    answer = client.post(f"{roadmap}/market", headers=HTMX).text

    (panel,) = re.findall(r'<section id="market".*?</section>', answer, re.S)
    assert set(suggestions(panel)) == {REDIS, KUBERNETES}
    assert 'id="market" hx-swap-oob="true"' in answer  # swapped out of band


def test_the_mandatory_baseline_is_never_suggested(client: TestClient, today: date) -> None:
    roadmap = market_open_roadmap(client, today, {**MARKET_DEMAND, AI_CODING: 20})

    page = client.get(roadmap).text

    assert AI_CODING in rows(page, "data-gap-item")
    assert AI_CODING not in suggestions(page)
    assert REDIS in suggestions(page)


def test_suggesting_a_skill_adds_nothing_to_the_gap(client: TestClient, today: date) -> None:
    roadmap = market_open_roadmap(client, today)

    page = client.get(roadmap).text

    assert REDIS in suggestions(page)
    assert REDIS not in rows(page, "data-gap-item")
    assert REDIS not in rows(page, "data-covered-item")
    assert not rows(page, "data-adjustment")


def test_a_target_skill_with_low_demand_stays_in_the_gap(client: TestClient, today: date) -> None:
    roadmap = market_open_roadmap(client, today, {"Redis": 16})  # nobody asks for Docker

    gap = rows(client.get(roadmap).text, "data-gap-item")

    assert DOCKER in gap
    assert FASTAPI in gap


def test_the_suggestion_click_adds_the_skill_to_the_gap_at_beginner_and_stops_suggesting_it(
    client: TestClient, today: date
) -> None:
    roadmap = market_open_roadmap(client, today)
    page = client.get(roadmap).text
    (form,) = re.findall(r'<form[^>]*data-suggestion-form="Redis"[^>]*>(.*?)</form>', page, re.S)
    assert 'name="level" value="Beginner"' in form
    assert 'name="name" value="Redis"' in form

    page = client.post(
        f"{roadmap}/additions", data={"name": "Redis", "level": "Beginner"}, headers=HTMX
    ).text

    assert rows(page, "data-gap-item")[REDIS] == gap_item("missing", "none", "Beginner")
    assert REDIS not in suggestions(page)
    assert KUBERNETES in suggestions(page)


def test_undoing_an_added_suggestion_offers_it_again(client: TestClient, today: date) -> None:
    roadmap = market_open_roadmap(client, today)
    page = client.post(
        f"{roadmap}/additions", data={"name": "Redis", "level": "Beginner"}, headers=HTMX
    ).text

    page = client.post(undo_url(page, "add", REDIS), headers=HTMX).text

    assert REDIS not in rows(page, "data-gap-item")
    assert REDIS in suggestions(page)


def test_an_excluded_skill_is_not_suggested_again(client: TestClient, today: date) -> None:
    roadmap = market_open_roadmap(client, today)
    client.post(f"{roadmap}/additions", data={"name": "Redis", "level": "Beginner"}, headers=HTMX)
    page = client.post(f"{roadmap}/exclusions", data={"skill_id": REDIS}, headers=HTMX).text

    assert REDIS not in suggestions(page)
    assert REDIS not in suggestions(client.get(roadmap).text)
    assert KUBERNETES in suggestions(page)


def test_a_skill_the_profile_already_has_is_not_suggested(client: TestClient, today: date) -> None:
    create_developer(client)
    add_graph_skill(client, REDIS, "Intermediate", "2")
    roadmap = choose_template(client, "python-backend").url.path
    use_market_search(client, FakeMarketSearch(job_post_results(26, MARKET_DEMAND)))
    client.post(f"{roadmap}/market", headers=HTMX)

    assert REDIS not in suggestions(client.get(roadmap).text)


def test_suggestions_are_listed_below_the_minimum_sample_with_the_market_data_notice(
    client: TestClient, today: date
) -> None:
    roadmap = market_open_roadmap(client, today, posts=12)  # the minimum is 20

    page = client.get(roadmap).text

    assert "data-market-notice" in page
    assert suggestions(page)[REDIS] == {"count": "12", "percent": "100", "name": "Redis"}


def store_legacy_baseline_exclusion(client: TestClient, roadmap: str) -> None:
    """What an older version left behind: the baseline excluded, and a path without it."""
    app = cast(FastAPI, client.app)
    roadmap_id = int(roadmap.rsplit("/", 1)[1])
    with Session(app.state.engine) as session:
        session.add(
            GapAdjustment.storing(
                roadmap_id, gap.GapAdjustment.exclude(CustomSkillRef(baseline_id(client)))
            )
        )
        version = session.exec(
            select(PathVersion).where(PathVersion.roadmap_id == roadmap_id)
        ).one()
        (baseline_step,) = [s for s in version.steps if s.custom_skill_id == baseline_id(client)]
        session.delete(baseline_step)
        session.commit()


def test_a_stored_baseline_exclusion_is_ignored_and_the_path_diff_says_why(
    client: TestClient,
) -> None:
    roadmap = open_roadmap(client)
    store_legacy_baseline_exclusion(client, roadmap)

    page = client.get(roadmap).text

    assert baseline_in(page) == gap_item("missing", "none", "Beginner")
    assert rows(page, "data-excluded-item") == {}
    changes = rows(page, "data-change")
    assert changes[AI_CODING] == {"change": "added", "reason": "always part of the path"}
    assert rows(page, "data-adjustment") == {}  # the ignored exclusion is not listed


def test_a_capped_addition_is_listed_as_counting_at_beginner(client: TestClient) -> None:
    roadmap = open_roadmap(client)

    page = add_to_gap(client, roadmap, AI_CODING, "Expert").text

    assert "Added <strong" in page
    assert "at Expert (counts at Beginner)" in page
    page = add_to_gap(client, roadmap, "Rust", "Expert").text
    assert page.count("counts at Beginner") == 1  # not on Rust's line


def test_a_plain_form_refusal_to_exclude_the_baseline_is_the_full_page_with_the_error(
    client: TestClient,
) -> None:
    roadmap = open_roadmap(client)

    response = client.post(
        f"{roadmap}/exclusions", data={"custom_skill_id": str(baseline_id(client))}
    )

    assert response.status_code == 422
    assert "<html" in response.text
    assert "always part of the path: it cannot be excluded" in response.text


# --- Market suggestions: skills the LLM finds outside the graph (#156) ------------------------


def llm_market_roadmap(
    client: TestClient,
    mentions: dict[str, int],
    readings: dict[str, PostSkills] | None = None,
    posts: int = 20,
) -> str:
    """A Python backend roadmap whose `posts` fake job posts a fake model reads: post `i`
    asks for each skill of `mentions` whose number of posts is above `i` (or as `readings`
    says). Names the graph does not know become candidates."""
    roadmap = open_roadmap(client)
    use_market_search(client, FakeMarketSearch(job_post_results(posts, mentions)))
    use_chat_models(client, FakePostReader(by_post=readings or demand_readings(posts, mentions)))
    assert client.post(f"{roadmap}/market", headers=HTMX).status_code == 200
    return roadmap


def suggestion_item(page: str, name: str) -> str:
    (item,) = re.findall(rf'<li[^>]*data-custom-skill="{re.escape(name)}".*?</li>', page, re.S)
    return item


def test_a_skill_the_llm_finds_outside_the_graph_in_enough_posts_is_suggested_as_a_custom_skill(
    client: TestClient, today: date
) -> None:
    roadmap = llm_market_roadmap(client, {"Redis": 20, "Rust": 10, "Elixir": 3})

    page = client.get(roadmap).text

    found = suggestions(page)
    assert list(found) == [REDIS, "Rust"]  # ranked with the graph suggestions; Elixir: 15%
    assert found["Rust"] == {"count": "10", "percent": "50", "name": "Rust", "kind": "custom"}
    assert "custom skill" in suggestion_item(page, "Rust")


def asks_for(*names: str) -> PostSkills:
    return PostSkills(
        skills=[PostSkill(name=name, requirement=Requirement.REQUIRED) for name in names]
    )


FULL_WIDTH_RUST = "\uff32\uff35\uff33\uff34"
FULL_WIDTH_REDIS = "\uff32\uff25\uff24\uff29\uff33"


def test_candidate_spellings_are_folded_and_counted_once_per_post(
    client: TestClient, today: date
) -> None:
    readings = {
        "company0 We use": asks_for("Rust", FULL_WIDTH_RUST),  # one skill, once in a post
        "company1 We use": asks_for("rust"),
        "company2 We use": asks_for(" RUST "),
        "company3 We use": asks_for("Rust"),
    }  # 4 of 20 posts: 20%; no spelling alone reaches it

    page = client.get(llm_market_roadmap(client, {}, readings)).text

    assert suggestions(page)["Rust"] == {
        "count": "4",
        "percent": "20",
        "name": "Rust",
        "kind": "custom",
    }


def test_the_click_adds_a_new_skill_as_a_custom_skill_at_beginner_and_undo_offers_it_again(
    client: TestClient, today: date
) -> None:
    roadmap = llm_market_roadmap(client, {"Rust": 10})
    (form,) = re.findall(
        r'<form[^>]*hx-post="([^"]*)"[^>]*data-suggestion-form="Rust"[^>]*>(.*?)</form>',
        client.get(roadmap).text,
        re.S,
    )
    assert form[0] == f"{roadmap}/additions"  # the existing add route
    fields = dict(re.findall(r'name="([a-z]+)" value="([^"]*)"', form[1]))
    assert fields == {"name": "Rust", "level": "Beginner"}

    page = client.post(form[0], data=fields, headers=HTMX).text

    assert rows(page, "data-gap-item")["Rust"] == gap_item("missing", "none", "Beginner")
    assert "Rust" not in suggestions(page)
    with Session(cast(FastAPI, client.app).state.engine) as session:
        assert session.exec(
            select(CustomSkill).where(CustomSkill.name_key == skill_name_key("Rust"))
        ).one()
    assert "Rust" not in suggestions(client.get(roadmap).text)

    page = client.post(undo_url(page, "add", "Rust"), headers=HTMX).text

    assert "Rust" not in rows(page, "data-gap-item")
    assert suggestions(page)["Rust"]["count"] == "10"


def store_custom_skill(client: TestClient, name: str) -> None:
    """A custom skill the developer added elsewhere: stored, but not in their profile."""
    with Session(cast(FastAPI, client.app).state.engine) as session:
        session.add(CustomSkill(developer_id=1, name=name, name_key=skill_name_key(name)))
        session.commit()


def test_a_candidate_naming_an_existing_graph_or_custom_skill_is_never_shown_as_new(
    client: TestClient, today: date
) -> None:
    readings = {f"company{i} We use": asks_for(FULL_WIDTH_REDIS, "ELIXIR") for i in range(10)}
    roadmap = open_roadmap(client)
    use_market_search(client, FakeMarketSearch(job_post_results(20, {})))
    use_chat_models(client, FakePostReader(by_post=readings))
    client.post(f"{roadmap}/market", headers=HTMX)
    store_custom_skill(client, "Elixir")  # stored after the check: there, a candidate

    found = suggestions(client.get(roadmap).text)

    assert set(found) == {REDIS, "Elixir"}  # the graph's Redis; the stored Elixir
    assert found["Elixir"]["name"] == "Elixir"
    assert found[REDIS] == {"count": "10", "percent": "50", "name": "Redis"}


def test_a_candidate_the_profile_already_has_as_a_custom_skill_is_not_suggested(
    client: TestClient, today: date
) -> None:
    create_developer(client)
    add_custom_skill(client, "Elixir", "Intermediate", "2")
    roadmap = choose_template(client, "python-backend").url.path
    readings = {f"company{i} We use": asks_for("elixir", "Rust") for i in range(10)}
    use_market_search(client, FakeMarketSearch(job_post_results(20, {})))
    use_chat_models(client, FakePostReader(by_post=readings))
    client.post(f"{roadmap}/market", headers=HTMX)

    found = suggestions(client.get(roadmap).text)

    assert set(found) == {"Rust"}


def test_candidate_names_are_shown_escaped_and_length_limited(
    client: TestClient, today: date
) -> None:
    markup = '<img src=x onerror="alert(1)">'
    longest, too_long = "L" * 60, "T" * 61
    readings = {f"company{i} We use": asks_for(markup, longest, too_long) for i in range(10)}

    page = client.get(llm_market_roadmap(client, {}, readings)).text

    assert markup not in page
    assert "&lt;img src=x onerror=&#34;alert(1)&#34;&gt;" in suggestion_item(
        page, "&lt;img src=x onerror=&#34;alert(1)&#34;&gt;"
    )
    assert longest in suggestions(page)
    assert too_long not in page


@pytest.mark.parametrize(
    ("models", "outage"),
    [
        pytest.param((), False, id="no-llm"),
        pytest.param(
            (FakePostReader(by_post=demand_readings(20, {"Rust": 10})),), True, id="outage"
        ),
        pytest.param((FakePostReader(error=server_error()),), False, id="failure"),
    ],
)
def test_with_keyword_counting_only_nothing_new_is_suggested(
    client: TestClient, today: date, models: tuple[FakePostReader, ...], outage: bool
) -> None:
    roadmap = open_roadmap(client)
    use_market_search(client, FakeMarketSearch(job_post_results(20, {"Rust": 10, "Redis": 10})))
    use_chat_models(client, *models, outage=outage)

    answer = client.post(f"{roadmap}/market", headers=HTMX).text

    assert "counted by keyword match" in answer
    found = suggestions(client.get(roadmap).text)
    assert set(found) == {REDIS}  # Redis by keyword; Rust is only text, never a candidate


def test_an_added_suggestion_keeps_its_demand_in_the_market_table(
    client: TestClient, today: date
) -> None:
    roadmap = llm_market_roadmap(client, {"Rust": 10})

    page = add_to_gap(client, roadmap, "Rust").text

    rust = rows(page, "data-market-skill")["Rust"]
    assert (rust["required"], rust["nice"], rust["percent"]) == ("10", "0", "50")


def test_a_candidate_naming_a_target_skill_orders_the_path_like_its_name(
    client: TestClient, today: date
) -> None:
    full_width_docker = "".join(chr(ord(letter) + 0xFEE0) for letter in "Docker")
    readings = {f"company{i} We use": asks_for(full_width_docker) for i in range(20)}

    page = client.get(llm_market_roadmap(client, {}, readings)).text

    assert rows(page, "data-market-skill")[DOCKER]["percent"] == "100"
    steps = rows(page, "data-step")
    assert min(steps, key=lambda skill: int(steps[skill]["position"])) == DOCKER  # was 7th


def test_a_nice_to_have_name_weighs_half_like_a_nice_to_have_graph_skill(
    client: TestClient, today: date
) -> None:
    nice = Requirement.NICE_TO_HAVE
    readings = {
        f"company{i} We use": PostSkills(
            skills=[
                PostSkill(name="Rust", requirement=nice),
                PostSkill(name="Redis", requirement=nice),
            ]
        )
        for i in range(10)
    }
    roadmap = llm_market_roadmap(client, {}, readings)

    found = suggestions(client.get(roadmap).text)

    assert found["Rust"] == {"count": "10", "percent": "25", "name": "Rust", "kind": "custom"}
    assert found[REDIS] == {"count": "10", "percent": "25", "name": "Redis"}
    rust = rows(add_to_gap(client, roadmap, "Rust").text, "data-market-skill")["Rust"]
    assert (rust["required"], rust["nice"], rust["percent"]) == ("0", "10", "25")


# --- Gap feedback where the click was (#192) -------------------------------------------------


@pytest.mark.parametrize("change", ["exclude", "add", "undo"])
def test_after_a_gap_change_what_changed_shows_under_the_gap_form_before_the_path(
    client: TestClient, change: str
) -> None:
    roadmap = open_roadmap(client)
    if change == "undo":
        excluded = client.post(f"{roadmap}/exclusions", data={"skill_id": DOCKER}, headers=HTMX)
        response = client.post(undo_url(excluded.text, "exclude", DOCKER), headers=HTMX)
    elif change == "add":
        response = add_to_gap(client, roadmap, "Elixir")
    else:
        response = client.post(f"{roadmap}/exclusions", data={"skill_id": DOCKER}, headers=HTMX)
    assert_changes_under_the_gap_form(response.text, roadmap)


def assert_changes_under_the_gap_form(page: str, roadmap: str) -> None:
    gap_form = page.index(f'hx-post="{roadmap}/additions"')
    assert gap_form < page.index('id="what-changed"') < page.index('id="path"')
    assert page.index('id="gap"') < gap_form


def post_as_htmx_would(client: TestClient, page: str, marker: str) -> str:
    """Post the request of the element carrying `marker`, with its hx-vals, as htmx would."""
    (tag,) = opening_tags(page, marker)
    url = re.search(r'hx-post="([^"]+)"', tag)
    assert url
    values = re.search(r"hx-vals='([^']*)'", tag)
    response = client.post(url[1], data=json.loads(values[1]) if values else {}, headers=HTMX)
    assert response.status_code == 200
    return response.text


def test_the_enrichment_answer_after_a_gap_change_keeps_what_changed_under_the_gap_form(
    client: TestClient,
) -> None:
    roadmap = open_roadmap(client)
    use_chat_models(client, FakeChatModel(error=timeout_error()))  # the AI fails: a retry
    page = client.post(f"{roadmap}/exclusions", data={"skill_id": DOCKER}, headers=HTMX).text

    answer = post_as_htmx_would(client, page, "data-enrichment")  # fired on load

    assert_changes_under_the_gap_form(answer, roadmap)
    retried = post_as_htmx_would(client, answer, "data-retry-enrichment")
    assert_changes_under_the_gap_form(retried, roadmap)


def refusal_in(page: str, start: str, end: str) -> str:
    """The text of the page's only alert, which sits between `start` and `end`."""
    (alert,) = re.findall(r'<p [^>]*role="alert"[^>]*>([^<]+)</p>', page)
    assert page.index(start) < page.index('role="alert"') < page.index(end, page.index(start))
    return alert


@pytest.mark.parametrize(
    ("route", "data", "message"),
    [
        ("additions", {"name": "Rust", "level": "Guru"}, "Choose a target level"),
        ("additions", {"name": " ", "level": "Beginner"}, "Enter the name of the skill to add."),
        ("exclusions", {"skill_id": "999999"}, "That skill is not in this gap."),
    ],
    ids=["addition-bad-level", "addition-no-name", "exclusion-not-in-gap"],
)
def test_a_refused_gap_change_says_why_once_under_the_gap_form(
    client: TestClient, route: str, data: dict[str, str], message: str
) -> None:
    roadmap = open_roadmap(client)

    response = client.post(f"{roadmap}/{route}", data=data, headers=HTMX)

    assert response.status_code == 422
    assert message in refusal_in(response.text, "data-add-form", 'id="path"')


def test_a_refusal_leaves_what_changed_where_it_was_so_the_page_does_not_jump(
    client: TestClient,
) -> None:
    """At the top as the page opened, or under the gap form after an accepted change."""
    roadmap = open_roadmap(client)
    changed = client.post(f"{roadmap}/exclusions", data={"skill_id": DOCKER}, headers=HTMX).text
    opened = client.get(roadmap).text

    for page, under_the_form in ((opened, False), (changed, True)):
        (view,) = opening_tags(page, 'id="gap-view"')
        sent = re.search(r"hx-vals='([^']*)'", view)  # htmx adds it to every form inside
        data = {"name": " ", "level": "Beginner", **(json.loads(sent[1]) if sent else {})}

        refused = client.post(f"{roadmap}/additions", data=data, headers=HTMX).text

        assert "Enter the name" in refusal_in(refused, "data-add-form", 'id="path"')
        for shown in (page, refused):
            below = shown.index("data-add-form") < shown.index('id="what-changed"')
            assert below is under_the_form
        assert opening_tags(refused, 'id="gap-view"') == [view]


def gap_row_text(page: str, marker: str) -> str:
    """The text of the gap row whose opening tag carries `marker`."""
    start = page.index(marker, page.index('id="gap"'))
    row = page[start : page.index("</tr>", start)]
    return " ".join(re.sub(r"<[^>]+>", " ", row[row.index(">") + 1 :]).split())


def test_a_custom_skill_in_the_gap_carries_a_custom_skill_badge(client: TestClient) -> None:
    roadmap = open_roadmap(client)

    page = add_to_gap(client, roadmap, "Elixir", "Intermediate").text

    assert gap_row_text(page, 'data-custom-skill="Elixir"').startswith(
        "Elixir target skill custom skill none"
    )
    assert "custom skill" not in gap_row_text(page, f'data-skill-id="{FASTAPI}"')


# --- Gap forms without JavaScript (#153) -----------------------------------------------------


def test_a_plain_form_addition_redirects_to_the_roadmap_page_which_shows_it(
    client: TestClient,
) -> None:
    roadmap = open_roadmap(client)

    response = client.post(
        f"{roadmap}/additions", data={"name": "Rust", "level": "Beginner"}, follow_redirects=False
    )

    assert response.status_code == 303
    assert response.headers["location"] == roadmap
    page = client.get(roadmap).text
    assert rows(page, "data-gap-item")["Rust"] == gap_item("missing", "none", "Beginner")


def test_a_plain_form_exclusion_redirects_to_the_roadmap_page_which_shows_it(
    client: TestClient,
) -> None:
    roadmap = open_roadmap(client)

    response = client.post(
        f"{roadmap}/exclusions", data={"skill_id": DOCKER}, follow_redirects=False
    )

    assert response.status_code == 303
    assert response.headers["location"] == roadmap
    page = client.get(roadmap).text
    assert DOCKER not in rows(page, "data-gap-item")
    assert DOCKER in rows(page, "data-excluded-item")


@pytest.mark.parametrize(
    ("route", "data", "message"),
    [
        ("additions", {"name": "Rust", "level": "Guru"}, "Choose a target level"),
        ("additions", {"name": " ", "level": "Beginner"}, "Enter the name of the skill to add."),
        ("exclusions", {"skill_id": "999999"}, "That skill is not in this gap."),
    ],
    ids=["addition-bad-level", "addition-no-name", "exclusion-not-in-gap"],
)
def test_a_refused_plain_form_gap_change_is_the_full_page_with_the_error_and_stores_nothing(
    client: TestClient, route: str, data: dict[str, str], message: str
) -> None:
    roadmap = open_roadmap(client)

    response = client.post(f"{roadmap}/{route}", data=data, follow_redirects=False)

    assert response.status_code == 422
    assert "<html" in response.text
    assert 'role="alert"' in response.text and message in response.text
    assert rows(client.get(roadmap).text, "data-adjustment") == {}


def test_a_plain_form_undo_redirects_to_the_roadmap_page_with_the_gap_restored(
    client: TestClient,
) -> None:
    roadmap = open_roadmap(client)
    initial = rows(client.get(roadmap).text, "data-gap-item")
    page = client.post(f"{roadmap}/exclusions", data={"skill_id": DOCKER}, headers=HTMX).text

    response = client.post(undo_url(page, "exclude", DOCKER), follow_redirects=False)

    assert response.status_code == 303
    assert response.headers["location"] == roadmap
    page = client.get(roadmap).text
    assert rows(page, "data-gap-item") == initial
    assert rows(page, "data-adjustment") == {}


def test_a_plain_form_undo_of_an_unknown_adjustment_is_not_found_and_undoes_nothing(
    client: TestClient,
) -> None:
    roadmap = open_roadmap(client)
    page = client.post(f"{roadmap}/exclusions", data={"skill_id": DOCKER}, headers=HTMX).text
    unknown = undo_url(page, "exclude", DOCKER).replace("/adjustments/", "/adjustments/9")

    response = client.post(unknown, follow_redirects=False)

    assert response.status_code == 404
    assert DOCKER in rows(client.get(roadmap).text, "data-excluded-item")


GAP_FORMS = ["data-exclude-form", "data-undo-form", "data-add-form", "data-suggestion-form"]


def test_every_gap_form_also_posts_without_javascript(client: TestClient, today: date) -> None:
    roadmap = market_open_roadmap(client, today)
    add_to_gap(client, roadmap, "Rust")
    page = client.get(roadmap).text

    for marker in GAP_FORMS:
        tags = opening_tags(page, marker)
        assert tags, marker
        for tag in tags:
            assert tag.startswith("<form"), tag
            assert 'method="post"' in tag, tag
            hx_post = re.search(r'hx-post="([^"]+)"', tag)
            assert hx_post and f'action="{hx_post[1]}"' in tag, tag
            body = page[page.index(tag) : page.index("</form>", page.index(tag))]
            assert 'name="csrf_token"' in body, tag
    assert "hx-delete" not in page


@pytest.mark.parametrize("change", ["exclude", "add", "undo"])
def test_htmx_gap_changes_still_answer_the_gap_view_partial(
    client: TestClient, change: str
) -> None:
    roadmap = open_roadmap(client)
    excluded = client.post(f"{roadmap}/exclusions", data={"skill_id": DOCKER}, headers=HTMX)
    if change == "exclude":
        response = client.post(f"{roadmap}/exclusions", data={"skill_id": FASTAPI}, headers=HTMX)
    elif change == "add":
        response = add_to_gap(client, roadmap, "Rust")
    else:
        response = client.post(undo_url(excluded.text, "exclude", DOCKER), headers=HTMX)

    assert response.status_code == 200
    assert 'id="gap-view"' in response.text
    assert "<html" not in response.text
