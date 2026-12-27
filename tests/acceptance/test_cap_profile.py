"""Capability 1 — skill profile, over the JSON API (TestClient + temporary SQLite)."""

import logging
from datetime import UTC, date, datetime
from typing import Any, cast

import httpx2
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import Connection, Engine, event, text
from sqlalchemy.engine.interfaces import DBAPICursor
from sqlmodel import Session, create_engine, delete, select

from app.config import ModelChoice, Settings
from app.domain.gap import BASELINE_SKILL_NAME
from app.domain.github_import import FailureCause, Repo
from app.github import GitHubError
from app.main import create_app
from app.models import CustomSkill, Developer
from app.web import get_today
from tests.conftest import (
    FAKE_SESSION_KEY,
    LOCAL_URL,
    FakeChatModel,
    FakeGitHub,
    use_chat_models,
)
from tests.databases import SERVER, another_connection, stored_rows

V1_API = "/api/v1"
SESSION = f"{V1_API}/session"
DEVELOPERS = f"{V1_API}/developers"
PROFILE = f"{V1_API}/profile"
SKILLS = f"{PROFILE}/skills"
CUSTOM_SKILLS = f"{PROFILE}/custom-skills"
DOMAINS = f"{PROFILE}/domains"
RUNWAY = f"{PROFILE}/runway"
PREFERRED_MODEL = f"{PROFILE}/preferred-model"
IMPORT = f"{PROFILE}/github-import"
CONFIRM = f"{IMPORT}/confirmations"


def create_developer(
    client: TestClient, display_name: str = "Ada Example", email: str = "ada@example.com"
) -> httpx2.Response:
    """Create a profile, which signs its developer in."""
    return client.post(DEVELOPERS, json={"display_name": display_name, "email": email})


def choose_developer(client: TestClient, developer_id: int = 1) -> httpx2.Response:
    return client.put(f"{SESSION}/developer", json={"developer_id": developer_id})


def signed_in(client: TestClient) -> str | None:
    """The name of the developer the session is for."""
    developer = client.get(SESSION).json()["developer"]
    return developer and developer["display_name"]


def errors_of(response: httpx2.Response) -> dict[str, str]:
    """What a refused request answers: each refused field -> its message."""
    assert response.status_code == 422, response.text
    assert response.json()["type"] == "urn:waystack:problem:invalid-request"
    return {error["location"]: error["message"] for error in response.json()["errors"]}


# --- The profile and its session -------------------------------------------------------------


def test_a_display_name_of_exactly_80_characters_is_accepted(client: TestClient) -> None:
    assert create_developer(client, "A" * 80).status_code == 201

    assert signed_in(client) == "A" * 80


def test_creating_a_profile_with_a_taken_email_is_refused(client: TestClient) -> None:
    create_developer(client, "Ada Example", "ada@example.com")
    client.cookies.clear()

    response = create_developer(client, "Another Ada", "ADA@example.com")

    assert "already exists" in errors_of(response)["body.email"]
    assert [d["email"] for d in client.get(DEVELOPERS).json()] == ["ada@example.com"]


def test_the_skill_profile_without_a_session_needs_a_developer(client: TestClient) -> None:
    responses = [client.get(PROFILE), client.post(SKILLS, json={})]

    assert [response.status_code for response in responses] == [401, 401]


def test_a_session_for_a_deleted_developer_falls_back_to_the_picker(
    client: TestClient, settings: Settings
) -> None:
    create_developer(client)
    with Session(create_engine(settings.database_url)) as session:
        session.exec(delete(Developer))
        session.commit()

    assert signed_in(client) is None
    assert client.get(SESSION).json()["opens"] == "nothing"
    assert client.get(PROFILE).status_code == 401


def test_the_session_cookie_is_signed_with_the_secret_from_settings(
    client: TestClient, settings: Settings
) -> None:
    create_developer(client)
    cookie = client.cookies["session"]
    assert FAKE_SESSION_KEY not in cookie

    forged = TestClient(
        create_app(settings.model_copy(update={"session_secret": None})), base_url=LOCAL_URL
    )
    with forged:
        forged.cookies.set("session", cookie)

        assert signed_in(forged) is None  # a cookie signed with another key is ignored


def test_no_secret_value_is_stored_in_the_database(client: TestClient, settings: Settings) -> None:
    create_developer(client)
    add_custom_skill(client, "Rust")

    stored = str(stored_rows(create_engine(settings.database_url)))
    assert "Rust" in stored
    assert FAKE_SESSION_KEY not in stored


def test_no_employment_status_is_asked_or_stored(client: TestClient) -> None:
    schemas = cast(FastAPI, client.app).openapi()["components"]["schemas"]
    asked = {field for schema in schemas.values() for field in schema.get("properties", {})}
    stored = {column.name for column in Developer.__table__.columns}  # pyright: ignore[reportAttributeAccessIssue]

    assert "display_name" in asked & stored
    assert not {name for name in asked | stored if "employ" in name or "job_status" in name}


# --- Skills of the graph and custom skills -----------------------------------------------------

FULL_WIDTH_PYTHON = "\uff30\uff39\uff34\uff28\uff2f\uff2e"
FULL_WIDTH_RUST = "\uff32\uff35\uff33\uff34"
NEXT_JS, PYTHON, DOCKER, FASTAPI = 113, 75, 13, 430


def add_graph_skill(
    client: TestClient, skill_id: int, level: str = "Intermediate", years: int = 2
) -> httpx2.Response:
    return client.post(SKILLS, json={"skill_id": skill_id, "level": level, "years": years})


def add_custom_skill(
    client: TestClient, name: str, level: str = "Beginner", years: int = 1
) -> httpx2.Response:
    return client.post(CUSTOM_SKILLS, json={"name": name, "level": level, "years": years})


def profile_skills(client: TestClient) -> dict[int | str, tuple[str, int, str]]:
    """Each skill of the profile, by graph ID or custom name: (level, years, source)."""
    return {
        s["skill"]["skill_id"] or s["skill"]["label"]: (s["level"], s["years"], s["source"])
        for s in client.get(PROFILE).json()["skills"]
    }


def test_a_search_finds_a_skill_and_the_ones_below_it_with_their_parent_path(
    client: TestClient,
) -> None:
    create_developer(client)

    found = [skill["label"] for skill in client.get("/api/v1/skills", params={"q": "node"}).json()]

    assert {"JavaScript › Node.js", "JavaScript › Node.js › Next.js"} <= set(found)
    assert "Python" not in found


@pytest.mark.parametrize(
    "skill_id", ["²", "٣", "-1", "1.5", "abc", "", 1.5, -1, True, int("9" * 30)]
)
def test_a_malformed_graph_skill_id_is_refused_like_an_unknown_one(
    client: TestClient, skill_id: object
) -> None:
    create_developer(client)

    response = client.post(SKILLS, json={"skill_id": skill_id, "level": "Beginner", "years": 1})

    assert list(errors_of(response)) == ["body.skill_id"]
    assert profile_skills(client) == {}


@pytest.mark.parametrize(
    ("first", "again"), [("Rust", " rust "), ("Rust", " RUST "), ("Ärlang", "ärlang")]
)
def test_adding_the_same_custom_skill_twice_updates_it(
    client: TestClient, settings: Settings, first: str, again: str
) -> None:
    create_developer(client)
    assert add_custom_skill(client, first, "Beginner", 0).status_code == 201

    assert add_custom_skill(client, again, "Intermediate", 2).status_code == 200

    assert profile_skills(client) == {first: ("Intermediate", 2, "manual")}
    with Session(create_engine(settings.database_url)) as session:
        assert len(session.exec(select(CustomSkill)).all()) == 2  # and the baseline


def test_a_custom_skill_created_by_a_concurrent_request_is_reused(
    client: TestClient, settings: Settings
) -> None:
    """Another request of theirs stores "RUST" between our lookup and our insert: no 500, one
    row."""
    create_developer(client)
    engine: Engine = cast(FastAPI, client.app).state.engine
    raced: list[str] = []

    def concurrent_insert(
        _conn: Connection, cursor: DBAPICursor, statement: str, *_args: object
    ) -> None:
        if statement.startswith("INSERT INTO custom_skills") and not raced:
            raced.append(statement)
            cursor.execute(
                "INSERT INTO custom_skills (developer_id, name, name_key)"
                " VALUES (1, 'RUST', 'rust')"
            )

    event.listen(engine, "before_cursor_execute", concurrent_insert)
    try:
        response = add_custom_skill(client, "Rust", "Advanced", 3)
    finally:
        event.remove(engine, "before_cursor_execute", concurrent_insert)

    assert raced
    assert response.status_code == 201
    assert profile_skills(client) == {"RUST": ("Advanced", 3, "manual")}
    with Session(create_engine(settings.database_url)) as session:
        assert [skill.name for skill in session.exec(select(CustomSkill))] == [
            BASELINE_SKILL_NAME,
            "RUST",
        ]


@pytest.mark.skipif(SERVER is not None, reason="the trigger is SQLite's")
def test_a_custom_skill_that_was_skipped_without_a_twin_is_an_error(client: TestClient) -> None:
    """ON CONFLICT DO NOTHING also skips a clash on the id; a trigger stands in for one."""
    create_developer(client)
    with cast(FastAPI, client.app).state.engine.begin() as connection:
        connection.execute(
            text(
                "CREATE TRIGGER skipped BEFORE INSERT ON custom_skills"
                " BEGIN SELECT RAISE(IGNORE); END"
            )
        )

    with pytest.raises(RuntimeError, match="not stored"):
        add_custom_skill(client, "Rust")


@pytest.mark.parametrize("name", ["Next.js", "next.js", "  PYTHON ", FULL_WIDTH_PYTHON])
def test_a_custom_skill_named_like_a_graph_skill_is_refused(client: TestClient, name: str) -> None:
    create_developer(client)

    response = add_custom_skill(client, name)

    assert "is in the skill graph" in errors_of(response)["body.name"]
    assert profile_skills(client) == {}


@pytest.mark.parametrize("years", [1.5, -1, 51, "abc", "", "3", None])
def test_years_that_are_not_a_whole_number_from_0_to_50_are_refused_and_nothing_is_stored(
    client: TestClient, years: object
) -> None:
    create_developer(client)
    row = add_graph_skill(client, NEXT_JS, "Beginner", 1).headers["location"]
    rating = {"level": "Expert", "years": years}

    responses = [
        client.post(SKILLS, json={"skill_id": PYTHON, **rating}),
        client.post(CUSTOM_SKILLS, json={"name": "Rust", **rating}),
        client.put(row, json=rating),
        client.post(CONFIRM, json={"skills": [{"skill_id": FASTAPI, **rating}]}),
        client.post(CONFIRM, json={"skills": [{"name": "Elixir", **rating}]}),
    ]

    for response in responses:
        assert [location.split(".")[-1] for location in errors_of(response)] == ["years"]
    assert profile_skills(client) == {NEXT_JS: ("Beginner", 1, "manual")}


@pytest.mark.parametrize("years", [0, 3, 50])
def test_whole_years_from_0_to_50_are_stored_as_given(client: TestClient, years: int) -> None:
    create_developer(client)

    assert add_graph_skill(client, NEXT_JS, "Expert", years).status_code == 201

    assert profile_skills(client) == {NEXT_JS: ("Expert", years, "manual")}


def test_editing_a_custom_skill_with_an_unknown_level_is_refused(client: TestClient) -> None:
    create_developer(client)
    row = add_custom_skill(client, "Elixir", "Beginner", 1).headers["location"]

    refused = client.put(row, json={"level": "Guru", "years": 2})

    assert list(errors_of(refused)) == ["body.level"]
    assert profile_skills(client) == {"Elixir": ("Beginner", 1, "manual")}


def test_removing_a_skill_leaves_the_others(client: TestClient) -> None:
    create_developer(client)
    add_custom_skill(client, "Rust")
    row = add_graph_skill(client, NEXT_JS).headers["location"]

    assert client.delete(row).status_code == 204

    assert list(profile_skills(client)) == ["Rust"]


# --- Import from GitHub: detected skills the developer confirms ------------------------------


def pushed(day: str) -> datetime:
    return datetime.fromisoformat(day).replace(tzinfo=UTC)


DEMO_REPOS = [
    Repo(
        name="shop-api",
        pushed_at=pushed("2025-06-01"),
        languages={"Python": 9_000, "Rust": 1_000},
        topics=("fastapi",),
        files={"pyproject.toml": '[project]\ndependencies = ["fastapi"]', "Dockerfile": ""},
    ),
    Repo(
        name="data-notebooks",
        pushed_at=pushed("2023-12-01"),
        languages={"Python": 5_000},
        topics=(),
        files={},
    ),
]


def import_github(client: TestClient, username: str = "dev-example") -> httpx2.Response:
    return client.post(IMPORT, json={"username": username})


def detected(client: TestClient) -> dict[str, dict[str, Any]]:
    """The skills an import of the fake GitHub detects, by name."""
    return {skill["name"]: skill for skill in import_github(client).json()["detected"]}


def confirm(client: TestClient, *skills: dict[str, object]) -> httpx2.Response:
    """Take detected skills into the profile: Beginner with 1 year unless they say more."""
    return client.post(
        CONFIRM, json={"skills": [{"level": "Beginner", "years": 1, **skill} for skill in skills]}
    )


def test_importing_a_username_lists_detected_skills_with_evidence_level_and_years(
    client: TestClient, fake_github: FakeGitHub
) -> None:
    create_developer(client)
    fake_github.repos = DEMO_REPOS

    found = detected(client)

    def clues(name: str) -> set[tuple[str, str, str]]:
        return {(c["repo"], c["signal"], c["detail"]) for c in found[name]["clues"]}

    python, fastapi = found["Python"], found["FastAPI"]
    assert {
        ("shop-api", "language", "Python, 90% of bytes"),
        ("data-notebooks", "language", "Python, 100% of bytes"),
    } <= clues("Python")
    # 2 repos; Dec 2023 → Jun 2025: 1.5 years, dropped to 1
    assert (python["skill_id"], python["level"], python["years"]) == (PYTHON, "Intermediate", 1)
    assert {
        ("shop-api", "dependency", "pyproject.toml depends on fastapi"),
        ("shop-api", "topic", "fastapi"),
    } <= clues("FastAPI")
    assert (fastapi["level"], fastapi["years"]) == ("Beginner", 0)
    assert found["Rust"]["skill_id"] is None


def test_importing_writes_nothing_until_a_detected_skill_is_confirmed(
    client: TestClient, fake_github: FakeGitHub, settings: Settings
) -> None:
    create_developer(client)
    fake_github.repos = DEMO_REPOS

    assert detected(client)

    assert profile_skills(client) == {}
    stored = str(stored_rows(create_engine(settings.database_url)))
    for from_github in ("shop-api", "dev-example", "Rust", "pyproject"):
        assert from_github not in stored


def test_adding_an_imported_skill_again_by_hand_updates_it_and_keeps_its_source(
    client: TestClient,
) -> None:
    """`source` is who first added the skill: it never changes after creation (#28)."""
    create_developer(client)
    confirm(client, {"skill_id": PYTHON}, {"name": "Rust"})

    add_graph_skill(client, PYTHON, "Advanced", 5)
    add_custom_skill(client, "Rust", "Intermediate", 2)

    assert profile_skills(client) == {
        PYTHON: ("Advanced", 5, "github"),
        "Rust": ("Intermediate", 2, "github"),
    }


def test_a_detected_custom_skill_matches_the_profile_by_its_normalised_name(
    client: TestClient, fake_github: FakeGitHub
) -> None:
    create_developer(client)
    add_custom_skill(client, FULL_WIDTH_RUST, "Advanced", 4)
    fake_github.repos = DEMO_REPOS

    assert detected(client)["Rust"]["profile_skill"]["level"] == "Advanced"
    (kept,) = confirm(client, {"name": "Rust"}).json()

    assert kept["outcome"] == "kept"
    assert list(profile_skills(client).values()) == [("Advanced", 4, "manual")]


def test_use_suggested_replaces_level_and_years_and_keeps_the_source(client: TestClient) -> None:
    create_developer(client)
    add_graph_skill(client, PYTHON, "Expert", 8)
    add_custom_skill(client, "Rust", "Advanced", 4)

    replaced = confirm(
        client,
        {"skill_id": PYTHON, "level": "Intermediate", "replace": True},
        {"name": "Rust", "level": "Intermediate", "years": 2, "replace": True},
    )

    assert [skill["outcome"] for skill in replaced.json()] == ["replaced", "replaced"]
    assert profile_skills(client) == {
        PYTHON: ("Intermediate", 1, "manual"),
        "Rust": ("Intermediate", 2, "manual"),
    }


def test_after_a_github_failure_manual_entry_still_works(
    client: TestClient, fake_github: FakeGitHub
) -> None:
    create_developer(client)
    fake_github.error = GitHubError(FailureCause.TIMEOUT)

    failure = import_github(client).json()["failure"]

    assert "GitHub took too long to answer" in failure["message"]
    assert "add your skills by hand" in failure["message"]
    assert add_graph_skill(client, PYTHON, "Beginner", 1).status_code == 201


def test_a_partial_import_says_why_some_repos_could_not_be_read(
    client: TestClient, fake_github: FakeGitHub
) -> None:
    create_developer(client)
    fake_github.repos = DEMO_REPOS
    fake_github.failures = (FailureCause.TIMEOUT, FailureCause.NOT_FOUND)

    message = import_github(client).json()["failure"]["message"]

    assert "2 of 4 repositories could not be read" in message
    assert "not found on GitHub (1); GitHub took too long to answer (1)" in message
    assert "limit" not in message


def test_an_import_that_reads_no_repo_gives_the_cause(
    client: TestClient, fake_github: FakeGitHub
) -> None:
    create_developer(client)
    fake_github.failures = (FailureCause.SERVER_ERROR,)

    imported = import_github(client).json()

    assert (imported["repos_read"], imported["detected"]) == (0, [])
    assert (
        "No repository could be read: GitHub had an error on its side."
        in (imported["failure"]["message"])
    )


@pytest.mark.parametrize("has_token", [True, False])
@pytest.mark.parametrize("refused", [True, False], ids=["refused", "partial"])
def test_a_rate_limited_import_suggests_a_token_only_when_none_is_set(
    client: TestClient, fake_github: FakeGitHub, refused: bool, has_token: bool
) -> None:
    create_developer(client)
    fake_github.has_token = has_token
    if refused:
        fake_github.error = GitHubError(FailureCause.RATE_LIMIT)
    else:
        fake_github.repos = DEMO_REPOS
        fake_github.failures = (FailureCause.RATE_LIMIT,)

    message = import_github(client).json()["failure"]["message"]

    assert "GitHub is limiting requests" in message
    assert ("setting GITHUB_TOKEN" in message) is not has_token


# --- Preferred model -------------------------------------------------------------------------

ANTHROPIC = ModelChoice(provider="anthropic", model="claude-haiku-5-5")
OPENAI = ModelChoice(provider="openai", model="gpt-x")


def test_the_model_picker_lists_a_model_the_fallbacks_repeat_once(client: TestClient) -> None:
    use_chat_models(
        client,
        FakeChatModel(),
        FakeChatModel(),
        FakeChatModel(),
        choices=(OPENAI, ANTHROPIC, OPENAI),  # LLM_FALLBACKS repeats the main model
    )
    create_developer(client)

    assert client.get(PREFERRED_MODEL).json()["choices"] == [
        {"name": "openai:gpt-x", "label": "OpenAI · gpt-x"},
        {"name": "anthropic:claude-haiku-5-5", "label": "Anthropic · claude-haiku-5-5"},
    ]


@pytest.mark.parametrize("choice", ["ollama:llama3.1", "garbage", "openai:gpt-x "])
def test_an_unknown_preferred_model_is_refused_with_422(client: TestClient, choice: str) -> None:
    use_chat_models(client, FakeChatModel(), choices=(OPENAI,))
    create_developer(client)

    refused = client.put(PREFERRED_MODEL, json={"preferred_model": choice})

    assert list(errors_of(refused)) == ["body.preferred_model"]
    assert client.get(PREFERRED_MODEL).json()["preferred_model"] is None


# --- Runway: stored as a date that never moves, so its age is asked about (#131) ---------------


def set_runway(client: TestClient, duration: str) -> None:
    assert client.put(RUNWAY, json={"duration": duration}).status_code == 200


def later_today(client: TestClient, day: date) -> None:
    """Move the app's today forward, as if the developer came back on `day`."""
    cast(FastAPI, client.app).dependency_overrides[get_today] = lambda: day


def test_a_runway_duration_is_stored_as_a_date(client: TestClient, today: date) -> None:
    create_developer(client)

    set_runway(client, "6 months")

    with Session(cast(FastAPI, client.app).state.engine) as session:
        developer = session.exec(select(Developer)).one()
        assert developer.runway_end == date(2027, 6, 5)  # 180 days from the fixed today


def test_a_runway_value_appears_in_no_log_record(
    client: TestClient, today: date, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    create_developer(client)

    set_runway(client, "6 months")
    client.get(RUNWAY)
    client.delete(RUNWAY)

    assert "2027-06-05" not in caplog.text
    assert "6 months" not in caplog.text


def test_a_runway_set_30_days_ago_is_not_asked_about_but_one_set_31_days_ago_is(
    client: TestClient, today: date
) -> None:
    create_developer(client)
    set_runway(client, "6 months")

    later_today(client, date(2027, 1, 6))  # 30 days on
    assert client.get(RUNWAY).json()["stale"] is False

    later_today(client, date(2027, 1, 7))  # 31 days on
    old = client.get(RUNWAY).json()
    assert (old["stale"], old["duration"], old["set_on"]) == (True, "6 months", "2026-12-07")


def test_a_runway_whose_end_has_passed_says_so(client: TestClient, today: date) -> None:
    create_developer(client)
    set_runway(client, "10 weeks")  # ends 15 Feb 2027

    later_today(client, date(2027, 2, 15))
    assert client.get(RUNWAY).json()["passed"] is False

    later_today(client, date(2027, 2, 16))
    assert client.get(RUNWAY).json()["passed"] is True


# --- Domain experience: domains the developer has worked in, with whole years -------------


def add_domain(
    client: TestClient, domain: str = "healthtech", years: object = 3
) -> httpx2.Response:
    return client.post(DOMAINS, json={"domain": domain, "years": years})


def domains(client: TestClient) -> dict[str, int]:
    """The domain experience of the profile: domain -> years."""
    return {row["domain"]: row["years"] for row in client.get(DOMAINS).json()}


@pytest.mark.parametrize("years", [-1, 51, 1.5, "three", "", "3", None])
def test_domain_years_are_validated_like_skill_years_and_nothing_is_stored(
    client: TestClient, years: object
) -> None:
    create_developer(client)

    assert list(errors_of(add_domain(client, "fintech", years))) == ["body.years"]
    assert domains(client) == {}


@pytest.mark.parametrize("years", [0, 50])
def test_domain_years_from_0_to_50_are_stored(client: TestClient, years: int) -> None:
    create_developer(client)

    assert add_domain(client, "fintech", years).status_code == 201

    assert domains(client) == {"fintech": years}


@pytest.mark.parametrize("domain", ["", "   ", "x" * 41])
def test_a_blank_or_too_long_domain_is_refused_and_nothing_is_stored(
    client: TestClient, domain: str
) -> None:
    create_developer(client)

    assert list(errors_of(add_domain(client, domain))) == ["body.domain"]
    assert domains(client) == {}


@pytest.mark.parametrize(
    ("first", "again", "stored"),
    [
        ("fintech", " FINTECH ", "fintech"),  # an entry of the known list
        ("  Space   Tech ", "space  tech", "Space Tech"),  # free text: trimmed
    ],
)
def test_domains_are_deduplicated_ignoring_case_and_spaces(
    client: TestClient, first: str, again: str, stored: str
) -> None:
    create_developer(client)
    add_domain(client, first, 2)

    assert add_domain(client, again, 5).status_code == 200

    assert domains(client) == {stored: 5}


def test_editing_domain_experience_with_invalid_years_is_refused(client: TestClient) -> None:
    create_developer(client)
    row = add_domain(client, "healthtech", 3).headers["location"]

    assert list(errors_of(client.put(row, json={"years": 51}))) == ["body.years"]
    assert domains(client) == {"healthtech": 3}


def test_two_identical_domain_submits_at_once_store_one_row_with_the_last_years(
    client: TestClient,
) -> None:
    create_developer(client)
    engine = cast(Engine, cast(FastAPI, client.app).state.engine)
    raced: list[bool] = []

    def other_request(conn: Connection, *args: object) -> None:
        """Just before this request inserts the domain it found missing, another request
        stores it."""
        statement = str(args[1])
        if raced or not statement.startswith("INSERT INTO domain_experience"):
            return
        raced.append(True)
        with another_connection(engine).begin() as other:
            other.execute(
                text(
                    "INSERT INTO domain_experience (developer_id, domain, domain_key, years)"
                    " VALUES (1, 'fintech', 'fintech', 1)"
                )
            )

    event.listen(engine, "before_cursor_execute", other_request)
    try:
        response = add_domain(client, "fintech", 5)
    finally:
        event.remove(engine, "before_cursor_execute", other_request)

    assert raced
    assert response.status_code in (200, 201)
    assert domains(client) == {"fintech": 5}
