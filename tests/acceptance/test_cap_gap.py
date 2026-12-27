"""Capability 2 — gap analysis, over the JSON API (TestClient + temporary SQLite)."""

import json
from pathlib import Path
from typing import Any, cast

import httpx2
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlmodel import Session, select

from app.config import Settings
from app.domain import gap as gap_rules
from app.domain.gap import CustomSkillRef
from app.domain.goal_templates import GoalTemplateError
from app.domain.market import PostSkill, PostSkills, Requirement
from app.domain.skill_graph import skill_name_key
from app.main import create_app
from app.models import CustomSkill, GapAdjustment, PathVersion, Roadmap, RoadmapTarget
from tests.acceptance.test_cap_profile import (
    add_custom_skill,
    add_graph_skill,
    create_developer,
    errors_of,
)
from tests.conftest import (
    FakeMarketSearch,
    FakePostReader,
    demand_readings,
    job_post_results,
    server_error,
    use_chat_models,
    use_market_search,
)

ROADMAPS = "/api/v1/roadmaps"
TEMPLATE_IDS = [
    "python-backend",
    "react-frontend",
    "devops-engineer",
    "ai-engineer",
    "flutter-mobile",
    "data-engineer",
]
AI_CODING = "AI-assisted coding"  # the baseline skill, a custom skill in every gap
GIT, PYTHON, SQL, API, REST_API, FASTAPI, POSTGRESQL, DOCKER = 233, 75, 92, 221, 377, 430, 14, 13
NEXT_JS, NODE_JS, JAVASCRIPT = 113, 33, 7
REDIS, KUBERNETES = 19, 88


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


def choose_template(
    client: TestClient, template_id: str = "python-backend", **answers: object
) -> str:
    """The URL of the roadmap of this goal template: a new one, or the one it had."""
    response = client.post(ROADMAPS, json={"template_id": template_id, **answers})
    assert response.status_code in (200, 201), response.text
    return f"{ROADMAPS}/{response.json()['id']}"


def open_roadmap(client: TestClient, template_id: str = "python-backend") -> str:
    create_developer(client)
    return choose_template(client, template_id)


def by_skill(rows: list[dict[str, Any]]) -> dict[int | str, dict[str, Any]]:
    """Each row by its graph skill ID, or by its label for a custom skill, in order."""
    return {row["skill"]["skill_id"] or row["skill"]["label"]: row for row in rows}


def shown(rows: list[dict[str, Any]]) -> dict[int | str, tuple[str, str | None, str, bool]]:
    """The gap rows by skill, each as (kind, current level, target level, implied)."""
    return {
        skill: (row["kind"], row["current_level"], row["target_level"], row["implied"])
        for skill, row in by_skill(rows).items()
    }


MISSING_BEGINNER = ("missing", None, "Beginner", False)


def gap_of(client: TestClient, roadmap: str) -> dict[str, Any]:
    return client.get(f"{roadmap}/gap").json()


def add_to_gap(
    client: TestClient, roadmap: str, name: str, level: str = "Beginner"
) -> httpx2.Response:
    return client.post(f"{roadmap}/gap/additions", json={"name": name, "level": level})


def exclude(client: TestClient, roadmap: str, skill_id: int) -> dict[str, Any]:
    """Exclude a graph skill; returns the new gap."""
    response = client.post(f"{roadmap}/gap/exclusions", json={"skill_id": skill_id})
    assert response.status_code == 200, response.text
    return response.json()


def undo(client: TestClient, roadmap: str, skill: int | str) -> dict[str, Any]:
    """Undo the adjustment listed for `skill`; returns the new gap."""
    adjustment = by_skill(gap_of(client, roadmap)["adjustments"])[skill]
    response = client.delete(f"{roadmap}/gap/adjustments/{adjustment['id']}")
    assert response.status_code == 200, response.text
    return response.json()


def adjustments(gap: dict[str, Any]) -> list[tuple[str, str, str | None]]:
    return [(a["kind"], a["skill"]["label"], a["level"]) for a in gap["adjustments"]]


def test_a_template_gives_the_gap_and_the_already_covered_skills(client: TestClient) -> None:
    create_developer(client)
    add_graph_skill(client, PYTHON, "Advanced", 4)  # above the target: covered
    add_graph_skill(client, SQL, "Intermediate", 2)  # at the target: covered
    add_graph_skill(client, GIT, "Beginner", 1)  # below the target: level up
    add_custom_skill(client, "Rust", "Expert", 3)  # not a target: ignored

    gap = gap_of(client, choose_template(client, "python-backend"))

    assert shown(gap["items"]) == {
        GIT: ("level up", "Beginner", "Intermediate", False),
        API: ("missing", None, "Beginner", True),
        REST_API: ("missing", None, "Intermediate", False),
        FASTAPI: ("missing", None, "Intermediate", False),
        POSTGRESQL: ("missing", None, "Intermediate", False),
        DOCKER: MISSING_BEGINNER,
        AI_CODING: MISSING_BEGINNER,
    }
    assert {
        skill: (row["current_level"], row["target_level"])
        for skill, row in by_skill(gap["covered"]).items()
    } == {PYTHON: ("Advanced", "Intermediate"), SQL: ("Intermediate", "Intermediate")}
    # Skills are named with their parent path.
    assert by_skill(gap["items"])[REST_API]["skill"]["label"] == "API › REST API"


# --- The developer's own adjustments ------------------------------------------------------------


def test_adding_a_name_from_the_skill_graph_adds_that_skill_with_its_implied_parents(
    client: TestClient,
) -> None:
    roadmap = open_roadmap(client)

    gap = shown(add_to_gap(client, roadmap, " next.JS ", "Advanced").json()["items"])

    assert gap[NEXT_JS] == ("missing", None, "Advanced", False)
    assert gap[NODE_JS] == ("missing", None, "Beginner", True)
    assert gap[JAVASCRIPT] == ("missing", None, "Beginner", True)
    assert not any(isinstance(key, str) and key != AI_CODING for key in gap)  # none made


def test_undoing_adjustments_restores_the_previous_gap_and_persists(client: TestClient) -> None:
    roadmap = open_roadmap(client)
    initial = gap_of(client, roadmap)
    exclude(client, roadmap, DOCKER)
    gap = add_to_gap(client, roadmap, "Rust").json()
    assert set(by_skill(gap["adjustments"])) == {DOCKER, "Rust"}

    gap = undo(client, roadmap, DOCKER)
    assert shown(gap["items"]) == shown(initial["items"]) | {"Rust": MISSING_BEGINNER}

    assert undo(client, roadmap, "Rust") == initial == gap_of(client, roadmap)


def test_your_adjustments_lists_one_entry_per_skill_with_its_net_effect(
    client: TestClient,
) -> None:
    roadmap = open_roadmap(client)
    add_to_gap(client, roadmap, "Docker", "Intermediate")

    excluded = exclude(client, roadmap, DOCKER)

    for gap in (excluded, gap_of(client, roadmap)):
        assert adjustments(gap) == [("exclude", "Docker", None)]


def test_undoing_a_skills_entry_goes_back_to_its_adjustment_before(client: TestClient) -> None:
    roadmap = open_roadmap(client)
    add_to_gap(client, roadmap, "Docker", "Intermediate")
    exclude(client, roadmap, DOCKER)

    gap = undo(client, roadmap, DOCKER)

    assert adjustments(gap) == [("add", "Docker", "Intermediate")]
    assert shown(gap["items"])[DOCKER] == ("missing", None, "Intermediate", False)
    gap = undo(client, roadmap, DOCKER)
    assert adjustments(gap) == []
    assert shown(gap["items"])[DOCKER] == MISSING_BEGINNER


def test_adding_a_skill_again_lists_only_its_latest_level(client: TestClient) -> None:
    roadmap = open_roadmap(client)
    add_to_gap(client, roadmap, "Docker", "Intermediate")

    gap = add_to_gap(client, roadmap, "Docker", "Advanced").json()

    assert adjustments(gap) == [("add", "Docker", "Advanced")]
    assert shown(gap["items"])[DOCKER] == ("missing", None, "Advanced", False)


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
        return f"{ROADMAPS}/{other.id}"


def test_adjustments_belong_to_one_roadmap_and_leave_the_others_unaffected(
    client: TestClient,
) -> None:
    roadmap = open_roadmap(client)
    other = add_inactive_roadmap(client, roadmap)
    excluded = exclude(client, roadmap, DOCKER)
    add_to_gap(client, roadmap, "Rust")

    others = gap_of(client, other)

    assert DOCKER in by_skill(others["items"]) and "Rust" not in by_skill(others["items"])
    assert others["adjustments"] == []
    (exclusion,) = excluded["adjustments"]
    from_other = client.delete(f"{other}/gap/adjustments/{exclusion['id']}")
    assert from_other.status_code == 404
    assert [skill["skill_id"] for skill in gap_of(client, roadmap)["excluded"]] == [DOCKER]


def test_the_gap_respects_every_adjustment_after_a_profile_change(client: TestClient) -> None:
    """The issue's walk-through: exclude Docker, add Rust, undo, change the profile."""
    roadmap = open_roadmap(client)
    initial = shown(gap_of(client, roadmap)["items"])

    after_exclusion = exclude(client, roadmap, DOCKER)
    assert DOCKER not in shown(after_exclusion["items"])
    added = add_to_gap(client, roadmap, "Rust", "Beginner").json()
    assert shown(added["items"])["Rust"] == MISSING_BEGINNER
    assert undo(client, roadmap, "Rust") == after_exclusion

    add_graph_skill(client, FASTAPI, "Expert", 3)  # the profile changes
    add_custom_skill(client, "Rust", "Expert", 3)
    gap = gap_of(client, roadmap)
    assert DOCKER not in by_skill(gap["items"]) | by_skill(gap["covered"])
    assert [skill["skill_id"] for skill in gap["excluded"]] == [DOCKER]
    assert FASTAPI in by_skill(gap["covered"])
    assert set(shown(gap["items"])) == set(initial) - {DOCKER, FASTAPI}


def test_adding_a_custom_skill_the_profile_already_covers_keeps_the_adjustment(
    client: TestClient,
) -> None:
    roadmap = open_roadmap(client)
    add_custom_skill(client, "Rust", "Advanced", 2)

    gap = add_to_gap(client, roadmap, "rust", "Intermediate").json()

    assert "Rust" not in by_skill(gap["items"])
    rust = by_skill(gap["covered"])["Rust"]
    assert (rust["current_level"], rust["target_level"]) == ("Advanced", "Intermediate")
    assert adjustments(gap) == [("add", "Rust", "Intermediate")]


def test_adding_the_same_custom_skill_in_another_case_reuses_it(client: TestClient) -> None:
    roadmap = open_roadmap(client)
    add_to_gap(client, roadmap, "Ärlang", "Beginner")

    gap = shown(add_to_gap(client, roadmap, "ärlang", "Advanced").json()["items"])

    custom = {key: row for key, row in gap.items() if isinstance(key, str) and key != AI_CODING}
    assert custom == {"Ärlang": ("missing", None, "Advanced", False)}


# --- The baseline: always part of the path ----------------------------------------------------


def baseline_id(client: TestClient) -> int:
    """The stored id of the baseline custom skill."""
    app = cast(FastAPI, client.app)
    with Session(app.state.engine) as session:
        custom_skill_id = session.exec(
            select(CustomSkill.id).where(CustomSkill.name_key == skill_name_key(AI_CODING))
        ).one()
    assert custom_skill_id is not None  # a stored row
    return custom_skill_id


@pytest.mark.parametrize("level", ["Beginner", "Advanced"])
def test_a_profile_at_beginner_or_above_in_ai_assisted_coding_covers_the_baseline(
    client: TestClient, level: str
) -> None:
    create_developer(client)
    add_custom_skill(client, AI_CODING, level, 1)

    gap = gap_of(client, choose_template(client))

    assert AI_CODING not in by_skill(gap["items"])
    assert by_skill(gap["covered"])[AI_CODING]["target_level"] == "Beginner"


@pytest.mark.parametrize("name", [AI_CODING, "AI-Assisted  CODING"])
@pytest.mark.parametrize("level", ["Intermediate", "Advanced", "Expert"])
def test_adding_the_baseline_above_beginner_keeps_it_at_beginner_and_marks_the_cap(
    client: TestClient, name: str, level: str
) -> None:
    roadmap = open_roadmap(client)

    added = add_to_gap(client, roadmap, name, level).json()

    for gap in (added, gap_of(client, roadmap)):
        assert shown(gap["items"])[AI_CODING] == MISSING_BEGINNER
        (addition,) = gap["adjustments"]
        assert (addition["level"], addition["capped"]) == (level, True)


def test_a_re_plan_keeps_the_baseline_capped_after_an_addition_above_beginner(
    client: TestClient,
) -> None:
    roadmap = open_roadmap(client)
    add_to_gap(client, roadmap, AI_CODING, "Expert")

    exclude(client, roadmap, DOCKER)  # a re-plan
    gap = add_to_gap(client, roadmap, "Rust", "Expert").json()

    assert shown(gap["items"])[AI_CODING] == MISSING_BEGINNER
    capped = {skill: row["capped"] for skill, row in by_skill(gap["adjustments"]).items()}
    assert capped == {AI_CODING: True, DOCKER: False, "Rust": False}


def store_legacy_baseline_exclusion(client: TestClient, roadmap: str) -> None:
    """What an older version left behind: the baseline excluded, and a path without it."""
    app = cast(FastAPI, client.app)
    roadmap_id = int(roadmap.rsplit("/", 1)[1])
    with Session(app.state.engine) as session:
        session.add(
            GapAdjustment.storing(
                roadmap_id, gap_rules.GapAdjustment.exclude(CustomSkillRef(baseline_id(client)))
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
    client.get(f"{roadmap}/path")  # version 1
    store_legacy_baseline_exclusion(client, roadmap)

    path = client.get(f"{roadmap}/path").json()

    change = by_skill(path["changes"])[AI_CODING]
    assert (change["kind"], change["reason"]) == ("added", "always part of the path")
    stored = gap_of(client, roadmap)
    assert shown(stored["items"])[AI_CODING] == MISSING_BEGINNER
    assert (stored["excluded"], stored["adjustments"]) == ([], [])  # the ignored one is not listed


# --- Market suggestions: skills the market asks for outside the goal (#110) --------------------

MARKET_DEMAND = {"Docker": 21, "Redis": 16, "Kubernetes": 6, "GraphQL": 2}


def check_market(client: TestClient, roadmap: str) -> dict[str, Any]:
    response = client.post(f"{roadmap}/market")
    assert response.status_code == 200, response.text
    return response.json()


def market_open_roadmap(
    client: TestClient, mentions: dict[str, int] | None = None, posts: int = 26
) -> str:
    """A Python backend roadmap with a market snapshot of `posts` fake job posts."""
    roadmap = open_roadmap(client)
    use_market_search(client, FakeMarketSearch(job_post_results(posts, mentions or MARKET_DEMAND)))
    check_market(client, roadmap)
    return roadmap


def suggestions(client: TestClient, roadmap: str) -> dict[int | str, tuple[int, int]]:
    """The suggested skills, by graph ID or name: (posts, percent), in order."""
    return {
        s["skill"]["skill_id"] or s["skill"]["name"]: (s["posts"], s["percent"])
        for s in client.get(f"{roadmap}/market").json()["suggestions"]
    }


def test_a_skill_outside_the_goal_asked_for_in_enough_posts_is_suggested_with_count_and_share(
    client: TestClient,
) -> None:
    roadmap = market_open_roadmap(client)

    assert suggestions(client, roadmap) == {
        REDIS: (16, 62),
        KUBERNETES: (6, 23),
    }  # GraphQL (8%) is too rare; Docker is a target skill already


def test_the_mandatory_baseline_is_never_suggested(client: TestClient) -> None:
    roadmap = market_open_roadmap(client, {**MARKET_DEMAND, AI_CODING: 20})

    assert AI_CODING in by_skill(gap_of(client, roadmap)["items"])
    found = suggestions(client, roadmap)
    assert REDIS in found and AI_CODING not in found


def test_suggesting_a_skill_adds_nothing_to_the_gap(client: TestClient) -> None:
    roadmap = market_open_roadmap(client)

    gap = gap_of(client, roadmap)

    assert REDIS in suggestions(client, roadmap)
    assert REDIS not in by_skill(gap["items"]) | by_skill(gap["covered"])
    assert gap["adjustments"] == []


def test_a_target_skill_with_low_demand_stays_in_the_gap(client: TestClient) -> None:
    roadmap = market_open_roadmap(client, {"Redis": 16})  # nobody asks for Docker

    assert {DOCKER, FASTAPI} <= set(by_skill(gap_of(client, roadmap)["items"]))


def test_an_added_suggestion_is_no_longer_suggested_until_it_is_undone(
    client: TestClient,
) -> None:
    roadmap = market_open_roadmap(client)

    gap = add_to_gap(client, roadmap, "Redis").json()

    assert shown(gap["items"])[REDIS] == MISSING_BEGINNER
    assert set(suggestions(client, roadmap)) == {KUBERNETES}
    gap = undo(client, roadmap, REDIS)
    assert REDIS not in by_skill(gap["items"])
    assert set(suggestions(client, roadmap)) == {REDIS, KUBERNETES}


def test_an_excluded_skill_is_not_suggested_again(client: TestClient) -> None:
    roadmap = market_open_roadmap(client)
    add_to_gap(client, roadmap, "Redis")
    exclude(client, roadmap, REDIS)

    assert set(suggestions(client, roadmap)) == {KUBERNETES}


def test_a_skill_the_profile_already_has_is_not_suggested(client: TestClient) -> None:
    create_developer(client)
    add_graph_skill(client, REDIS, "Intermediate", 2)
    roadmap = choose_template(client, "python-backend")
    use_market_search(client, FakeMarketSearch(job_post_results(26, MARKET_DEMAND)))
    check_market(client, roadmap)

    assert set(suggestions(client, roadmap)) == {KUBERNETES}


def test_suggestions_are_listed_below_the_minimum_sample_with_the_market_data_notice(
    client: TestClient,
) -> None:
    roadmap = market_open_roadmap(client, posts=12)  # the minimum is 20

    assert client.get(f"{roadmap}/market").json()["snapshot"]["notice"]
    assert suggestions(client, roadmap)[REDIS] == (12, 100)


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
    check_market(client, roadmap)
    return roadmap


def test_a_skill_the_llm_finds_outside_the_graph_in_enough_posts_is_suggested_as_a_custom_skill(
    client: TestClient,
) -> None:
    roadmap = llm_market_roadmap(client, {"Redis": 20, "Rust": 10, "Elixir": 3})

    found = suggestions(client, roadmap)

    # Ranked with the graph suggestions; Elixir: 15%.
    assert list(found.items()) == [(REDIS, (20, 100)), ("Rust", (10, 50))]


def asks_for(*names: str, requirement: Requirement = Requirement.REQUIRED) -> PostSkills:
    return PostSkills(skills=[PostSkill(name=name, requirement=requirement) for name in names])


FULL_WIDTH_RUST = "\uff32\uff35\uff33\uff34"
FULL_WIDTH_REDIS = "\uff32\uff25\uff24\uff29\uff33"


def test_candidate_spellings_are_folded_and_counted_once_per_post(client: TestClient) -> None:
    readings = {
        "company0 We use": asks_for("Rust", FULL_WIDTH_RUST),  # one skill, once in a post
        "company1 We use": asks_for("rust"),
        "company2 We use": asks_for(" RUST "),
        "company3 We use": asks_for("Rust"),
    }  # 4 of 20 posts: 20%; no spelling alone reaches it

    assert suggestions(client, llm_market_roadmap(client, {}, readings)) == {"Rust": (4, 20)}


def test_a_new_skill_is_added_as_a_custom_skill_and_undo_offers_it_again(
    client: TestClient,
) -> None:
    roadmap = llm_market_roadmap(client, {"Rust": 10})
    (rust,) = client.get(f"{roadmap}/market").json()["suggestions"]
    assert rust["skill"] == {"name": "Rust", "skill_id": None, "custom_skill_id": None}

    gap = add_to_gap(client, roadmap, "Rust").json()

    assert shown(gap["items"])["Rust"] == MISSING_BEGINNER
    assert by_skill(gap["items"])["Rust"]["skill"]["custom_skill_id"] is not None
    assert suggestions(client, roadmap) == {}
    assert "Rust" not in by_skill(undo(client, roadmap, "Rust")["items"])
    assert suggestions(client, roadmap) == {"Rust": (10, 50)}


def store_custom_skill(client: TestClient, name: str) -> None:
    """A custom skill the developer added elsewhere: stored, but not in their profile."""
    with Session(cast(FastAPI, client.app).state.engine) as session:
        session.add(CustomSkill(developer_id=1, name=name, name_key=skill_name_key(name)))
        session.commit()


def test_a_candidate_naming_an_existing_graph_or_custom_skill_is_never_shown_as_new(
    client: TestClient,
) -> None:
    readings = {f"company{i} We use": asks_for(FULL_WIDTH_REDIS, "ELIXIR") for i in range(10)}
    roadmap = llm_market_roadmap(client, {}, readings)
    store_custom_skill(client, "Elixir")  # stored after the check: there, a candidate

    # The graph's Redis; the stored Elixir.
    assert suggestions(client, roadmap) == {REDIS: (10, 50), "Elixir": (10, 50)}


def test_a_candidate_the_profile_already_has_as_a_custom_skill_is_not_suggested(
    client: TestClient,
) -> None:
    create_developer(client)
    add_custom_skill(client, "Elixir", "Intermediate", 2)
    roadmap = choose_template(client, "python-backend")
    readings = {f"company{i} We use": asks_for("elixir", "Rust") for i in range(10)}
    use_market_search(client, FakeMarketSearch(job_post_results(20, {})))
    use_chat_models(client, FakePostReader(by_post=readings))
    check_market(client, roadmap)

    assert set(suggestions(client, roadmap)) == {"Rust"}


def test_candidate_names_are_length_limited(client: TestClient) -> None:
    longest, too_long = "L" * 60, "T" * 61
    readings = {f"company{i} We use": asks_for(longest, too_long) for i in range(10)}

    roadmap = llm_market_roadmap(client, {}, readings)

    assert set(suggestions(client, roadmap)) == {longest}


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
    client: TestClient, models: tuple[FakePostReader, ...], outage: bool
) -> None:
    roadmap = open_roadmap(client)
    use_market_search(client, FakeMarketSearch(job_post_results(20, {"Rust": 10, "Redis": 10})))
    use_chat_models(client, *models, outage=outage)

    checked = check_market(client, roadmap)

    assert checked["ai_unavailable"] is not None
    # Redis by keyword; Rust is only text, never a candidate.
    assert set(suggestions(client, roadmap)) == {REDIS}


def demand_of(client: TestClient, roadmap: str) -> dict[int | str, tuple[int, int, int]]:
    """The market's demand per skill of the gap: (required, nice to have, percent)."""
    snapshot = client.get(f"{roadmap}/market").json()["snapshot"]
    return {
        skill: (row["required"], row["nice_to_have"], row["percent"])
        for skill, row in by_skill(snapshot["skills"]).items()
    }


def test_an_added_suggestion_keeps_its_demand_in_the_market_table(client: TestClient) -> None:
    roadmap = llm_market_roadmap(client, {"Rust": 10})

    add_to_gap(client, roadmap, "Rust")

    assert demand_of(client, roadmap)["Rust"] == (10, 0, 50)


def test_a_candidate_naming_a_target_skill_orders_the_path_like_its_name(
    client: TestClient,
) -> None:
    full_width_docker = "".join(chr(ord(letter) + 0xFEE0) for letter in "Docker")
    readings = {f"company{i} We use": asks_for(full_width_docker) for i in range(20)}

    roadmap = llm_market_roadmap(client, {}, readings)

    assert demand_of(client, roadmap)[DOCKER] == (20, 0, 100)
    first = client.get(f"{roadmap}/path").json()["steps"][0]
    assert first["skill"]["skill_id"] == DOCKER  # was 7th


def test_a_nice_to_have_name_weighs_half_like_a_nice_to_have_graph_skill(
    client: TestClient,
) -> None:
    nice = asks_for("Rust", "Redis", requirement=Requirement.NICE_TO_HAVE)
    roadmap = llm_market_roadmap(client, {}, {f"company{i} We use": nice for i in range(10)})

    assert suggestions(client, roadmap) == {"Rust": (10, 25), REDIS: (10, 25)}
    add_to_gap(client, roadmap, "Rust")
    assert demand_of(client, roadmap)["Rust"] == (0, 10, 25)


# --- Refusals that the website shows as they are ------------------------------------------------


def test_a_refused_addition_says_what_to_enter(client: TestClient) -> None:
    roadmap = open_roadmap(client)

    assert errors_of(add_to_gap(client, roadmap, "  ")) == {
        "body.name": "Enter the name of the skill to add."
    }
    assert errors_of(add_to_gap(client, roadmap, "x" * 61)) == {
        "body.name": "A skill name has at most 60 characters."
    }
