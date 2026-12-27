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
from tests.acceptance.test_cap_path import open_python_backend
from tests.acceptance.test_cap_progress import EVIDENCE, evidence_url
from tests.conftest import FakeGitHub

HTMX = {"HX-Request": "true"}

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


def create_developer(client: TestClient, display_name: str, email: str):
    return client.post("/developers", data={"display_name": display_name, "email": email})


def sign_in(client: TestClient) -> None:
    assert create_developer(client, "Ada Example", "ada@example.com").status_code == 200


def test_the_database_has_tables_to_protect(client: TestClient) -> None:
    assert {"developer", "profileskill", "custom_skills", "roadmap"} <= snapshot(client).keys()


@pytest.mark.parametrize("payload", PAYLOADS)
def test_a_payload_as_display_name_is_stored_as_plain_text(
    client: TestClient, payload: str
) -> None:
    before = snapshot(client)

    response = create_developer(client, payload, "bo@example.com")

    assert response.status_code == 200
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

    assert response.status_code in (200, 422)
    assert "already exists" not in response.text  # `OR '1'='1` must not match Ada's row
    assert_intact(
        before, snapshot(client), **({"developer": 1} if response.status_code == 200 else {})
    )


@pytest.mark.parametrize("payload", PAYLOADS)
def test_a_payload_as_a_custom_skill_name_is_stored_as_plain_text(
    client: TestClient, payload: str
) -> None:
    sign_in(client)
    before = snapshot(client)

    response = client.post(
        "/profile/custom-skills",
        data={"name": payload, "level": "Beginner", "years": "1"},
        headers=HTMX,
    )

    assert response.status_code == 200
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
    data = {"name": payload, "level": "Beginner", "years": "1"}
    client.post("/profile/custom-skills", data=data, headers=HTMX)
    before = snapshot(client)

    client.post("/profile/custom-skills", data=data, headers=HTMX)

    assert_intact(before, snapshot(client))  # the same skill, not a second row


@pytest.mark.parametrize("payload", PAYLOADS)
def test_a_payload_as_the_skill_search_matches_nothing_and_changes_nothing(
    client: TestClient, payload: str
) -> None:
    sign_in(client)
    before = snapshot(client)

    response = client.get("/profile/skill-options", params={"q": payload})

    assert response.status_code == 200
    assert "<option" not in response.text
    assert_intact(before, snapshot(client))


@pytest.mark.parametrize("wildcard", ["%", "_", "%%", "P_thon", "%ython", "\\"])
def test_the_skill_search_takes_percent_and_underscore_literally(
    client: TestClient, wildcard: str
) -> None:
    """The search filters the skill graph in memory, not with SQL `LIKE`: a wildcard
    matches only a skill name that really contains that character."""
    sign_in(client)

    response = client.get("/profile/skill-options", params={"q": wildcard})

    assert response.status_code == 200
    assert "<option" not in response.text


def test_the_skill_search_still_finds_a_plain_name(client: TestClient) -> None:
    sign_in(client)

    response = client.get("/profile/skill-options", params={"q": "python"})

    assert "Python" in response.text


@pytest.mark.parametrize("value", IDS)
@pytest.mark.parametrize(
    ("method", "path", "field"),
    [
        ("POST", "/profile/skills", "skill_id"),
        ("POST", "/profile/github-import/confirm-selected", "key"),
        ("POST", "/roadmaps/1/exclusions", "skill_id"),
        ("POST", "/roadmaps/1/exclusions", "custom_skill_id"),
        ("POST", "/roadmaps", "template_id"),
        ("POST", "/roadmaps/questions", "template_id"),
    ],
)
def test_a_payload_as_an_id_in_a_form_changes_nothing(
    client: TestClient, method: str, path: str, field: str, value: str
) -> None:
    open_python_backend(client)
    before = snapshot(client)
    data = {field: value, "level": "Beginner", "years": "1"}
    if field == "key":  # a detected skill, ticked
        data |= {"key": f"id:{value}", "selected": f"id:{value}"}

    response = client.request(method, path, data=data, headers=HTMX, follow_redirects=False)

    assert response.status_code < 500
    assert_intact(before, snapshot(client))


@pytest.mark.parametrize("value", IDS)
@pytest.mark.parametrize(
    ("method", "template"),
    [
        ("PUT", "/profile/skills/{}"),
        ("DELETE", "/profile/skills/{}"),
        ("POST", "/developers/{}/select"),
        ("POST", "/roadmaps/{}/activation"),
        ("GET", "/roadmaps/{}"),
        ("GET", "/roadmaps/1/versions/{}"),
        ("POST", "/roadmaps/1/adjustments/{}/delete"),
        ("POST", "/roadmaps/1/steps/{}/completion"),
        ("POST", "/roadmaps/{}/steps/1/completion"),
        ("POST", "/roadmaps/1/versions/{}/enrichment"),
    ],
)
def test_a_payload_as_an_id_in_a_path_is_refused_and_changes_nothing(
    client: TestClient, method: str, template: str, value: str
) -> None:
    open_python_backend(client)
    before = snapshot(client)
    path = template.format(value or "%20")

    response = client.request(method, path, headers=HTMX, follow_redirects=False)

    assert response.status_code < 500
    if value in PAYLOADS or value.startswith("1;"):
        assert response.status_code in (404, 405, 422)
    assert_intact(before, snapshot(client))


@pytest.mark.parametrize("payload", PAYLOADS)
def test_a_payload_as_a_gap_addition_name_is_stored_as_plain_text(
    client: TestClient, payload: str
) -> None:
    roadmap = open_python_backend(client)
    before = snapshot(client)

    response = client.post(
        f"{roadmap}/additions", data={"name": payload, "level": "Beginner"}, headers=HTMX
    )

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
    data = {"name": "Zig", "level": "Beginner", "years": "1", field: payload}

    response = client.post("/profile/custom-skills", data=data, headers=HTMX)

    assert response.status_code < 500
    assert_intact(before, snapshot(client), custom_skills=0)


@pytest.mark.parametrize("payload", PAYLOADS)
def test_a_payload_as_a_goal_text_adds_no_developer_or_skill(
    client: TestClient, payload: str
) -> None:
    sign_in(client)
    before = snapshot(client)

    for path in ("/roadmaps/questions", "/roadmaps/free-text"):
        response = client.post(path, data={"goal_text": payload, "goal_type": "role"}, headers=HTMX)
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
        ("/roadmaps/free-text", {"goal_text": "Python backend", "goal_type": payload}),
        ("/roadmaps", {"template_id": "python-backend"}),
        ("/roadmaps/questions", {"template_id": "python-backend"}),
    ):
        response = client.post(path, data={**extra, **answers}, headers=HTMX)
        assert response.status_code < 500

    assert_intact(before, snapshot(client))


@pytest.mark.parametrize("payload", PAYLOADS)
def test_a_payload_as_evidence_text_is_stored_as_plain_text(
    client: TestClient, payload: str
) -> None:
    page = client.get(open_python_backend(client)).text
    before = snapshot(client)
    text = f"{EVIDENCE} {payload}"

    response = client.post(evidence_url(page, 1), data={"text": text, "link": ""}, headers=HTMX)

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
    page = client.get(open_python_backend(client)).text
    before = snapshot(client)

    response = client.post(
        evidence_url(page, 1), data={"text": EVIDENCE, "link": payload}, headers=HTMX
    )

    assert response.status_code < 500
    assert_intact(before, snapshot(client))


@pytest.mark.parametrize("payload", PAYLOADS)
def test_a_payload_as_a_github_username_is_refused_without_a_lookup(
    client: TestClient, fake_github: FakeGitHub, payload: str
) -> None:
    sign_in(client)
    before = snapshot(client)

    response = client.post("/profile/github-import", data={"username": payload}, headers=HTMX)

    assert response.status_code == 422
    assert fake_github.usernames == []
    assert_intact(before, snapshot(client))


@pytest.mark.parametrize("payload", PAYLOADS)
def test_a_payload_as_a_custom_name_of_a_detected_skill_is_stored_as_plain_text(
    client: TestClient, payload: str
) -> None:
    sign_in(client)
    before = snapshot(client)

    response = client.post(
        "/profile/github-import/confirm-selected",
        data={
            "key": f"custom:{payload}",
            "level": "Beginner",
            "years": "1",
            "selected": f"custom:{payload}",
        },
        headers=HTMX,
    )

    assert response.status_code == 200
    with Session(engine_of(client)) as session:
        assert [
            s.name for s in session.exec(sql_select(CustomSkill)) if s.name != BASELINE_SKILL_NAME
        ] == [payload]
    assert_intact(before, snapshot(client), custom_skills=1, profileskill=1)
