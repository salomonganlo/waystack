"""JSON API, GitHub import and the settings of the skill profile (#259), through the HTTP
seam."""

from datetime import date
from typing import Any, cast

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlmodel import Session

from app.config import ModelChoice
from app.domain.github_import import FailureCause
from app.domain.profile import Level
from app.github import GitHubError
from app.github_import import MAX_CONFIRMED_SKILLS
from app.models import ProfileSkill
from app.web import get_today
from tests.acceptance.test_api_roadmaps import make_roadmap, problem_type
from tests.acceptance.test_cap_gap import DOCKER, FASTAPI
from tests.acceptance.test_cap_profile import (
    DEMO_REPOS,
    PYTHON,
    add_graph_skill,
    create_developer,
)
from tests.conftest import (
    FakeChatModel,
    FakeGitHub,
    use_chat_models,
)
from tests.databases import write_at_once

PROFILE = "/api/v1/profile"
IMPORT = f"{PROFILE}/github-import"
CONFIRM = f"{IMPORT}/confirmations"
OPENAI = ModelChoice(provider="openai", model="gpt-x")


def profile_skills(client: TestClient) -> dict[int | str, tuple[str, int, str]]:
    return {
        s["skill"]["skill_id"] or s["skill"]["label"]: (s["level"], s["years"], s["source"])
        for s in client.get(PROFILE).json()["skills"]
    }


def refused_at(response: Any) -> list[str]:
    assert (response.status_code, problem_type(response)) == (422, "invalid-request")
    return [error["location"] for error in response.json()["errors"]]


# --- Import from GitHub ----------------------------------------------------------------------


def test_an_import_lists_the_detected_skills_beside_the_own_ratings_and_stores_nothing(
    client: TestClient, fake_github: FakeGitHub
) -> None:
    create_developer(client)
    add_graph_skill(client, PYTHON, "Expert", "9")
    fake_github.repos = DEMO_REPOS

    found = client.post(IMPORT, json={"username": " dev-example "})

    assert found.status_code == 200, found.text
    assert fake_github.usernames == ["dev-example"]
    assert (found.json()["repos_read"], found.json()["failure"]) == (2, None)
    detected = {skill["name"]: skill for skill in found.json()["detected"]}
    python = detected["Python"]
    assert (python["skill_id"], python["level"], python["years"]) == (PYTHON, "Intermediate", 1)
    assert python["profile_skill"]["level"] == "Expert"
    assert {"repo": "shop-api", "signal": "file", "detail": "pyproject.toml"} in python["clues"]
    assert (detected["Rust"]["skill_id"], detected["Rust"]["profile_skill"]) == (None, None)
    assert profile_skills(client) == {PYTHON: ("Expert", 9, "manual")}


@pytest.mark.parametrize("cause", list(FailureCause))
def test_a_failing_github_answers_with_its_cause(
    client: TestClient, fake_github: FakeGitHub, cause: FailureCause
) -> None:
    create_developer(client)
    fake_github.error = GitHubError(cause)

    failed = client.post(IMPORT, json={"username": "dev-example"})

    assert failed.status_code == 200
    assert (failed.json()["repos_read"], failed.json()["detected"]) == (0, [])
    assert failed.json()["failure"]["causes"] == [cause]
    assert "by hand" in failed.json()["failure"]["message"]


def test_a_partial_import_lists_what_was_read_with_each_cause_once(
    client: TestClient, fake_github: FakeGitHub
) -> None:
    create_developer(client)
    fake_github.repos = DEMO_REPOS
    fake_github.failures = (FailureCause.TIMEOUT, FailureCause.RATE_LIMIT, FailureCause.TIMEOUT)

    partial = client.post(IMPORT, json={"username": "dev-example"}).json()

    assert partial["detected"]
    assert partial["failure"]["causes"] == ["rate limit", "timeout"]
    assert partial["failure"]["message"].startswith("3 of 5 repositories could not be read")


@pytest.mark.parametrize("username", ["", "-dev", "a/b", "x" * 40])
def test_an_invalid_username_never_reaches_github(
    client: TestClient, fake_github: FakeGitHub, username: str
) -> None:
    create_developer(client)

    assert refused_at(client.post(IMPORT, json={"username": username})) == ["body.username"]
    assert fake_github.usernames == []


def test_no_connection_or_write_is_held_while_github_is_read(
    client: TestClient, fake_github: FakeGitHub
) -> None:
    create_developer(client)
    engine = cast(FastAPI, client.app).state.engine
    held: list[int] = []

    def meanwhile() -> None:
        write_at_once(engine)
        held.append(engine.pool.checkedout())

    fake_github.meanwhile = meanwhile

    assert client.post(IMPORT, json={"username": "dev-example"}).status_code == 200
    assert held == [0]


def test_confirmed_skills_are_added_and_an_own_rating_stays_unless_replaced(
    client: TestClient,
) -> None:
    url = make_roadmap(client)  # knows Python, SQL and Git
    client.get(f"{url}/path")
    before = profile_skills(client)

    confirmed = client.post(
        CONFIRM,
        json={
            "skills": [
                {"skill_id": DOCKER, "level": "Expert", "years": 3},
                {"name": " Rust ", "level": "Beginner", "years": 0},
                {"skill_id": PYTHON, "level": "Beginner", "years": 1},
            ]
        },
    )

    assert confirmed.status_code == 200, confirmed.text
    assert [(c["outcome"], c["profile_skill"]["level"]) for c in confirmed.json()] == [
        ("added", "Expert"),
        ("added", "Beginner"),
        ("kept", "Advanced"),
    ]
    assert profile_skills(client) == {
        **before,
        DOCKER: ("Expert", 3, "github"),
        "Rust": ("Beginner", 0, "github"),
    }
    assert client.get(f"{url}/path").json()["version"] == 2  # re-planned once

    replaced = client.post(
        CONFIRM,
        json={"skills": [{"skill_id": PYTHON, "level": "Expert", "years": 8, "replace": True}]},
    )

    assert [c["outcome"] for c in replaced.json()] == ["replaced"]
    assert profile_skills(client)[PYTHON] == ("Expert", 8, "manual")  # its source stays


def test_a_skill_confirmed_twice_at_once_is_added_once(client: TestClient) -> None:
    create_developer(client)
    skills = [
        {"name": name, "level": "Beginner", "years": n} for n, name in enumerate(("Rust", "RUST"))
    ]

    confirmed = client.post(CONFIRM, json={"skills": skills})

    assert [c["outcome"] for c in confirmed.json()] == ["added", "kept"]
    assert profile_skills(client) == {"Rust": ("Beginner", 0, "github")}


@pytest.mark.parametrize(
    ("skill", "location"),
    [
        ({"skill_id": 99999}, "body.skills.1.skill_id"),
        ({"name": "Python"}, "body.skills.1.name"),
        ({"name": " "}, "body.skills.1.name"),
        ({}, "body.skills.1"),
        ({"skill_id": FASTAPI, "name": "Rust"}, "body.skills.1"),
        ({"skill_id": FASTAPI, "years": 51}, "body.skills.1.years"),
        ({"skill_id": FASTAPI, "level": "Guru"}, "body.skills.1.level"),
    ],
)
def test_one_refused_skill_refuses_all(
    client: TestClient, skill: dict[str, object], location: str
) -> None:
    create_developer(client)
    rating = {"level": "Beginner", "years": 1}

    refused = client.post(
        CONFIRM, json={"skills": [{"skill_id": DOCKER, **rating}, {**rating, **skill}]}
    )

    assert refused_at(refused) == [location]
    assert profile_skills(client) == {}
    assert refused_at(client.post(CONFIRM, json={"skills": []})) == ["body.skills"]


def test_one_confirmation_takes_at_most_the_maximum_of_skills(client: TestClient) -> None:
    create_developer(client)
    skills = [
        {"name": f"Skill {n}", "level": "Beginner", "years": 1}
        for n in range(MAX_CONFIRMED_SKILLS + 1)
    ]

    refused = client.post(CONFIRM, json={"skills": skills})
    assert refused_at(refused) == ["body.skills"]
    assert profile_skills(client) == {}

    assert client.post(CONFIRM, json={"skills": skills[1:]}).status_code == 200
    assert len(profile_skills(client)) == MAX_CONFIRMED_SKILLS


def test_a_confirmation_that_clashes_with_another_request_stores_nothing(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    create_developer(client)
    engine = cast(FastAPI, client.app).state.engine

    def looked_up_too_early(*args: Any, **kwargs: Any) -> None:
        """Another request adds the skill right after this one found it missing."""
        with Session(engine) as other:
            other.add(ProfileSkill(developer_id=1, skill_id=DOCKER, level=Level.EXPERT, years=5))
            other.commit()

    monkeypatch.setattr("app.github_import.profile_skill_of", looked_up_too_early)

    refused = client.post(
        CONFIRM, json={"skills": [{"skill_id": DOCKER, "level": "Beginner", "years": 1}]}
    )

    assert (refused.status_code, problem_type(refused)) == (409, "profile-changed")
    assert profile_skills(client) == {DOCKER: ("Expert", 5, "manual")}


# --- Domain experience -----------------------------------------------------------------------


def test_domains_are_added_updated_and_removed(client: TestClient) -> None:
    create_developer(client)

    added = client.post(f"{PROFILE}/domains", json={"domain": " FinTech ", "years": 3})
    again = client.post(f"{PROFILE}/domains", json={"domain": "FINTECH", "years": 4})
    url = added.headers["location"]
    rated = client.put(url, json={"years": 5})

    row = {"id": added.json()["id"], "domain": "fintech"}
    assert (added.status_code, added.json()) == (201, {**row, "years": 3})
    assert (again.status_code, again.json()) == (200, {**row, "years": 4})
    assert (rated.status_code, rated.json()) == (200, {**row, "years": 5})
    assert client.get(f"{PROFILE}/domains").json() == [{**row, "years": 5}]
    assert client.delete(url).status_code == 204
    assert client.get(f"{PROFILE}/domains").json() == []
    assert problem_type(client.put(url, json={"years": 5})) == "not-found"


@pytest.mark.parametrize(
    ("domain", "location"),
    [
        ({"domain": " ", "years": 1}, "body.domain"),
        ({"domain": "x" * 41, "years": 1}, "body.domain"),
        ({"domain": "fintech", "years": 51}, "body.years"),
        ({"domain": "fintech", "years": 1.5}, "body.years"),
    ],
)
def test_a_refused_domain_names_its_field(
    client: TestClient, domain: dict[str, object], location: str
) -> None:
    create_developer(client)

    assert refused_at(client.post(f"{PROFILE}/domains", json=domain)) == [location]


# --- Runway ----------------------------------------------------------------------------------


def test_the_runway_is_set_confirmed_and_cleared(client: TestClient, today: date) -> None:
    create_developer(client)
    runway = f"{PROFILE}/runway"
    assert problem_type(client.get(runway)) == "not-found"
    assert problem_type(client.post(f"{runway}/confirmation")) == "not-found"

    stored = client.put(runway, json={"duration": "10 weeks"})
    cast(FastAPI, client.app).dependency_overrides[get_today] = lambda: date(2027, 1, 18)
    old = client.get(runway).json()
    confirmed = client.post(f"{runway}/confirmation").json()

    assert stored.json() == {
        "set_on": "2026-12-07",
        "end": "2027-02-15",
        "duration": "10 weeks",
        "stale": False,
        "passed": False,
    }
    assert (old["end"], old["stale"]) == ("2027-02-15", True)
    assert (confirmed["set_on"], confirmed["end"], confirmed["stale"]) == (
        "2027-01-18",
        "2027-03-29",
        False,
    )
    assert client.delete(runway).status_code == 204
    assert client.get(runway).status_code == 404


@pytest.mark.parametrize("duration", ["", "soon", "0 months", "7 years", "61 months", "9" * 41])
def test_a_refused_duration_keeps_the_runway(
    client: TestClient, today: date, duration: str
) -> None:
    create_developer(client)
    client.put(f"{PROFILE}/runway", json={"duration": "10 weeks"})

    refused = client.put(f"{PROFILE}/runway", json={"duration": duration})

    assert refused_at(refused) == ["body.duration"]
    assert client.get(f"{PROFILE}/runway").json()["duration"] == "10 weeks"


# --- Preferred model -------------------------------------------------------------------------


def test_the_preferred_model_is_one_of_the_configured_ones(client: TestClient) -> None:
    create_developer(client)
    use_chat_models(client, FakeChatModel(), choices=(OPENAI,))
    url = f"{PROFILE}/preferred-model"
    default = {
        "preferred_model": None,
        "choices": [{"name": "openai:gpt-x", "label": "OpenAI · gpt-x"}],
    }
    assert client.get(url).json() == default

    chosen = client.put(url, json={"preferred_model": "openai:gpt-x"})
    refused = client.put(url, json={"preferred_model": "ollama:llama3.1"})

    assert chosen.json() == {**default, "preferred_model": "openai:gpt-x"}
    assert refused_at(refused) == ["body.preferred_model"]
    assert client.get(url).json() == chosen.json()
    assert client.put(url, json={"preferred_model": None}).json() == default


# --- A second developer ----------------------------------------------------------------------


def test_settings_and_imports_are_each_developers_own(
    client: TestClient, today: date, fake_github: FakeGitHub
) -> None:
    create_developer(client)
    use_chat_models(client, FakeChatModel(), choices=(OPENAI,))
    fake_github.repos = DEMO_REPOS
    add_graph_skill(client, PYTHON, "Expert", "9")
    domain = client.post(f"{PROFILE}/domains", json={"domain": "fintech", "years": 3})
    url = domain.headers["location"]
    client.put(f"{PROFILE}/runway", json={"duration": "10 weeks"})
    client.put(f"{PROFILE}/preferred-model", json={"preferred_model": "openai:gpt-x"})
    create_developer(client, "Grace Example", "grace@example.com")

    assert problem_type(client.put(url, json={"years": 1})) == "not-found"
    assert problem_type(client.delete(url)) == "not-found"
    assert client.get(f"{PROFILE}/domains").json() == []
    assert client.get(f"{PROFILE}/runway").status_code == 404
    client.delete(f"{PROFILE}/runway")
    assert client.get(f"{PROFILE}/preferred-model").json()["preferred_model"] is None
    detected = client.post(IMPORT, json={"username": "dev-example"}).json()["detected"]
    assert {skill["profile_skill"] for skill in detected} == {None}
    client.post(
        CONFIRM,
        json={"skills": [{"skill_id": PYTHON, "level": "Beginner", "years": 1, "replace": True}]},
    )
    assert profile_skills(client) == {PYTHON: ("Beginner", 1, "github")}

    client.post("/developers/1/select")
    assert client.get(f"{PROFILE}/domains").json() == [domain.json()]
    assert client.get(f"{PROFILE}/runway").json()["duration"] == "10 weeks"
    assert client.get(f"{PROFILE}/preferred-model").json()["preferred_model"] == "openai:gpt-x"
    assert profile_skills(client) == {PYTHON: ("Expert", 9, "manual")}


def test_the_domains_to_offer_are_the_pages_own(client: TestClient) -> None:
    create_developer(client)

    offered = client.get(f"{PROFILE}/domain-choices").json()

    assert offered[:2] == ["fintech", "healthtech"]
    page = client.get("/profile").text
    assert all(f'<option value="{domain}">' in page for domain in offered)
