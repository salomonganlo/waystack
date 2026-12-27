"""SQL injection guard (#22): injection payloads sent through every text input over HTTP are
stored or refused as plain text; no table is dropped and no other row changes."""

from typing import cast

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import Engine, func, inspect, select, table
from sqlmodel import Session
from sqlmodel import select as sql_select

from app.domain.gap import BASELINE_SKILL_NAME
from app.models import CustomSkill, Developer, EvidenceSubmission
from tests.acceptance.test_cap_gap import add_to_gap
from tests.acceptance.test_cap_path import FREE_TEXT, open_python_backend
from tests.acceptance.test_cap_profile import (
    CONFIRM,
    CUSTOM_SKILLS,
    SKILLS,
    V1_API,
    add_custom_skill,
    confirm,
    create_developer,
    import_github,
)
from tests.acceptance.test_cap_progress import EVIDENCE, submit_evidence
from tests.conftest import FakeGitHub

QUESTIONS = f"{V1_API}/goal-questions"
ROADMAPS = f"{V1_API}/roadmaps"
CHOSEN_DEVELOPER = f"{V1_API}/session/developer"

PAYLOADS = [
    "' OR '1'='1",
    "'; DROP TABLE developer; --",
    '" UNION SELECT * FROM developer --',
    "x'); DELETE FROM profileskill; --",
    "1 OR 1=1",
]
# Payloads that must also be safe where only a number, a name or a level is accepted.
IDS = [*PAYLOADS, "1; DROP TABLE developer", "-1", "9" * 30, ""]


def engine_of(client: TestClient) -> Engine:
    return cast(FastAPI, client.app).state.engine


def snapshot(client: TestClient) -> dict[str, int]:
    """Every table of the database with its row count."""
    engine = engine_of(client)
    names = inspect(engine).get_table_names()
    with engine.connect() as connection:
        return {
            name: connection.execute(select(func.count()).select_from(table(name))).scalar_one()
            for name in names
        }


def assert_intact(before: dict[str, int], after: dict[str, int], **grown: int) -> None:
    """No table is gone, and each count is as before, except the `grown` ones (by n rows)."""
    assert after.keys() == before.keys()
    assert after == {name: count + grown.get(name, 0) for name, count in before.items()}


def sign_in(client: TestClient) -> None:
    assert create_developer(client).status_code == 201


def test_the_database_has_tables_to_protect(client: TestClient) -> None:
    assert {"developer", "profileskill", "custom_skills", "roadmap"} <= snapshot(client).keys()


@pytest.mark.parametrize("payload", PAYLOADS)
def test_a_payload_as_display_name_is_stored_as_plain_text(
    client: TestClient, payload: str
) -> None:
    before = snapshot(client)

    response = create_developer(client, payload, "bo@example.com")

    assert response.status_code == 201
    with Session(engine_of(client)) as session:
        stored = session.exec(sql_select(Developer)).one()
    assert stored.display_name == payload
    # Each developer comes with their own baseline skill
    assert_intact(before, snapshot(client), developer=1, custom_skills=1)


@pytest.mark.parametrize("payload", PAYLOADS)
def test_a_payload_as_email_is_refused_and_changes_nothing(
    client: TestClient, payload: str
) -> None:
    before = snapshot(client)

    response = create_developer(client, "Bo Example", payload)

    assert response.status_code == 422
    assert "Enter a valid email address." in response.text
    assert_intact(before, snapshot(client))


@pytest.mark.parametrize("payload", PAYLOADS)
def test_a_payload_as_the_email_of_an_existing_profile_finds_no_one(
    client: TestClient, payload: str
) -> None:
    create_developer(client, "Ada Example", "ada@example.com")
    before = snapshot(client)

    response = create_developer(client, "Bo Example", f"{payload}@example.com")

    assert response.status_code in (201, 422)
    assert "already exists" not in response.text  # `OR '1'='1` must not match Ada's row
    assert_intact(
        before, snapshot(client), **({"developer": 1} if response.status_code == 201 else {})
    )


@pytest.mark.parametrize("payload", PAYLOADS)
def test_a_payload_as_a_custom_skill_name_is_stored_as_plain_text(
    client: TestClient, payload: str
) -> None:
    sign_in(client)
    before = snapshot(client)

    response = add_custom_skill(client, payload)

    assert response.status_code == 201
    with Session(engine_of(client)) as session:
        assert [
            skill.name
            for skill in session.exec(sql_select(CustomSkill))
            if skill.name != BASELINE_SKILL_NAME
        ] == [payload]
    assert_intact(before, snapshot(client), custom_skills=1, profileskill=1)


@pytest.mark.parametrize("payload", PAYLOADS)
def test_a_payload_as_a_custom_skill_name_is_found_again_by_its_own_name(
    client: TestClient, payload: str
) -> None:
    sign_in(client)
    add_custom_skill(client, payload)
    before = snapshot(client)

    assert add_custom_skill(client, payload).status_code == 200

    assert_intact(before, snapshot(client))  # the same skill, not a second row


@pytest.mark.parametrize("payload", PAYLOADS)
def test_a_payload_as_the_skill_search_matches_nothing_and_changes_nothing(
    client: TestClient, payload: str
) -> None:
    sign_in(client)
    before = snapshot(client)

    response = client.get(f"{V1_API}/skills", params={"q": payload})

    assert response.status_code == 200
    assert response.json() == []
    assert_intact(before, snapshot(client))


@pytest.mark.parametrize("wildcard", ["%", "_", "%%", "P_thon", "%ython", "\\"])
def test_the_skill_search_takes_percent_and_underscore_literally(
    client: TestClient, wildcard: str
) -> None:
    """The search filters the skill graph in memory, not with SQL `LIKE`: a wildcard
    matches only a skill name that really contains that character."""
    sign_in(client)

    response = client.get(f"{V1_API}/skills", params={"q": wildcard})

    assert response.status_code == 200
    assert response.json() == []


def test_the_skill_search_still_finds_a_plain_name(client: TestClient) -> None:
    sign_in(client)

    response = client.get(f"{V1_API}/skills", params={"q": "python"})

    assert "Python" in response.text


@pytest.mark.parametrize("value", IDS)
@pytest.mark.parametrize(
    ("path", "field"),
    [
        (SKILLS, "skill_id"),
        (CONFIRM, "skill_id"),
        (f"{ROADMAPS}/1/gap/additions", "skill_id"),
        (f"{ROADMAPS}/1/gap/exclusions", "skill_id"),
        (f"{ROADMAPS}/1/gap/exclusions", "custom_skill_id"),
        (ROADMAPS, "template_id"),
        (QUESTIONS, "template_id"),
        (CHOSEN_DEVELOPER, "developer_id"),
    ],
)
def test_a_payload_as_an_id_in_a_body_is_refused_and_changes_nothing(
    client: TestClient, path: str, field: str, value: str
) -> None:
    open_python_backend(client)
    before = snapshot(client)
    body: dict[str, object] = {field: value}
    if path in (SKILLS, CONFIRM) or path.endswith("additions"):
        body["level"] = "Beginner"
    if path in (SKILLS, CONFIRM):
        body["years"] = 1

    method = "PUT" if path == CHOSEN_DEVELOPER else "POST"
    response = client.request(method, path, json={"skills": [body]} if path == CONFIRM else body)

    assert response.status_code in (404, 422)
    assert_intact(before, snapshot(client))


@pytest.mark.parametrize("value", IDS)
@pytest.mark.parametrize(
    ("method", "template"),
    [
        ("PUT", "/profile/skills/{}"),
        ("DELETE", "/profile/skills/{}"),
        ("DELETE", "/profile/domains/{}"),
        ("POST", "/roadmaps/{}/activation"),
        ("GET", "/roadmaps/{}"),
        ("GET", "/roadmaps/1/path/versions/{}"),
        ("DELETE", "/roadmaps/1/gap/adjustments/{}"),
        ("DELETE", "/roadmaps/1/target-companies/{}"),
        ("POST", "/roadmaps/1/steps/{}/completion"),
        ("POST", "/roadmaps/{}/steps/1/completion"),
        ("POST", "/roadmaps/{}/path/enrichment"),
    ],
)
def test_a_payload_as_an_id_in_a_path_is_refused_and_changes_nothing(
    client: TestClient, method: str, template: str, value: str
) -> None:
    open_python_backend(client)
    before = snapshot(client)
    path = V1_API + template.format(value or "%20")
    body = {"level": "Expert", "years": 5} if method == "PUT" else None

    response = client.request(method, path, json=body)

    assert response.status_code in (404, 422)
    assert_intact(before, snapshot(client))


@pytest.mark.parametrize("payload", PAYLOADS)
def test_a_payload_as_a_gap_addition_name_is_stored_as_plain_text(
    client: TestClient, payload: str
) -> None:
    roadmap = open_python_backend(client)
    before = snapshot(client)

    response = add_to_gap(client, roadmap, payload)

    assert response.status_code == 200
    with Session(engine_of(client)) as session:
        names = [skill.name for skill in session.exec(sql_select(CustomSkill))]
    assert payload in names
    after = snapshot(client)
    assert after.keys() == before.keys()
    assert after["developer"] == before["developer"]
    assert after["profileskill"] == before["profileskill"]


@pytest.mark.parametrize("payload", PAYLOADS)
@pytest.mark.parametrize("field", ["level", "years"])
def test_a_payload_as_a_level_or_years_is_refused_and_changes_nothing(
    client: TestClient, payload: str, field: str
) -> None:
    sign_in(client)
    before = snapshot(client)
    skill = {"name": "Zig", "level": "Beginner", "years": 1, field: payload}

    response = client.post(CUSTOM_SKILLS, json=skill)

    assert response.status_code == 422
    assert_intact(before, snapshot(client), custom_skills=0)


@pytest.mark.parametrize("payload", PAYLOADS)
def test_a_payload_as_a_goal_text_adds_no_developer_or_skill(
    client: TestClient, payload: str
) -> None:
    sign_in(client)
    before = snapshot(client)

    for path in (QUESTIONS, FREE_TEXT):
        response = client.post(path, json={"goal": payload, "goal_type": "role"})
        assert response.status_code < 500
    after = snapshot(client)

    assert after.keys() == before.keys()
    for name in ("developer", "profileskill", "custom_skills", "skill"):
        assert after.get(name) == before.get(name)


@pytest.mark.parametrize("payload", PAYLOADS)
def test_a_payload_as_a_goal_type_or_answer_changes_nothing(
    client: TestClient, payload: str
) -> None:
    sign_in(client)
    before = snapshot(client)
    answers = {"hours_per_week": payload, "target_date": payload, "preferred_format": payload}

    for path, extra in (
        (FREE_TEXT, {"goal": "Python backend", "goal_type": payload}),
        (FREE_TEXT, {"goal": "Python backend", **answers}),
        (ROADMAPS, {"template_id": "python-backend", **answers}),
        (QUESTIONS, {"goal": "Python backend", "goal_type": payload}),
    ):
        assert client.post(path, json=extra).status_code == 422

    assert_intact(before, snapshot(client))


@pytest.mark.parametrize("payload", PAYLOADS)
def test_a_payload_as_evidence_text_is_stored_as_plain_text(
    client: TestClient, payload: str
) -> None:
    roadmap = open_python_backend(client)
    before = snapshot(client)
    text = f"{EVIDENCE} {payload}"

    response = submit_evidence(client, roadmap, 1, text)

    assert response.status_code == 200
    with Session(engine_of(client)) as session:
        stored = session.exec(sql_select(EvidenceSubmission)).all()
    assert [row.text for row in stored] == [text]
    # The claim of the review that ran is the one other new row (#314).
    assert_intact(before, snapshot(client), evidence_submission=1, running_check=1)


@pytest.mark.parametrize("payload", PAYLOADS)
def test_a_payload_as_an_evidence_link_is_refused_and_changes_nothing(
    client: TestClient, payload: str
) -> None:
    roadmap = open_python_backend(client)
    before = snapshot(client)

    response = submit_evidence(client, roadmap, 1, EVIDENCE, payload)

    assert response.status_code == 422
    assert_intact(before, snapshot(client))


@pytest.mark.parametrize("payload", PAYLOADS)
def test_a_payload_as_a_github_username_is_refused_without_a_lookup(
    client: TestClient, fake_github: FakeGitHub, payload: str
) -> None:
    sign_in(client)
    before = snapshot(client)

    response = import_github(client, payload)

    assert response.status_code == 422
    assert fake_github.usernames == []
    assert_intact(before, snapshot(client))


@pytest.mark.parametrize("payload", PAYLOADS)
def test_a_payload_as_a_custom_name_of_a_detected_skill_is_stored_as_plain_text(
    client: TestClient, payload: str
) -> None:
    sign_in(client)
    before = snapshot(client)

    response = confirm(client, {"name": payload})

    assert response.status_code == 200
    with Session(engine_of(client)) as session:
        assert [
            s.name for s in session.exec(sql_select(CustomSkill)) if s.name != BASELINE_SKILL_NAME
        ] == [payload]
    assert_intact(before, snapshot(client), custom_skills=1, profileskill=1)
