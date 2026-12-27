"""Numbers of thousands of digits and characters that cannot be stored are refused with a clear
error and never fail as a server error (#306)."""

import pytest
from fastapi.testclient import TestClient

from tests.acceptance.test_cap_path import open_python_backend
from tests.acceptance.test_cap_profile import CONFIRM, RUNWAY, SKILLS, create_developer
from tests.acceptance.test_cap_progress import problem
from tests.conftest import FakeChatModel, use_chat_models

LONG = "9" * 5000  # more digits than Python converts
JSON = {"Content-Type": "application/json"}


@pytest.mark.parametrize("number", [LONG, "9" * 30], ids=["thousands of digits", "30 digits"])
@pytest.mark.parametrize(
    ("method", "path", "body"),
    [
        ("PUT", "/buffer", '{"weeks": %s}'),
        ("PUT", "/market/minimum", '{"posts": %s}'),
        ("POST", "/gap/exclusions", '{"skill_id": %s}'),
        ("POST", "/gap/exclusions", '{"custom_skill_id": %s}'),
        ("POST", "/gap/additions", '{"skill_id": %s, "level": "Beginner"}'),
    ],
)
def test_a_roadmap_refuses_a_number_it_cannot_use(
    client: TestClient, method: str, path: str, body: str, number: str
) -> None:
    roadmap = open_python_backend(client)

    refused = client.request(method, f"{roadmap}{path}", content=body % number, headers=JSON)

    assert refused.status_code == (400 if number == LONG else 422)
    assert problem(refused)[1] in ("unreadable-body", "invalid-request")


def test_the_runway_and_the_import_refuse_it_too(client: TestClient) -> None:
    create_developer(client)

    long_text = client.put(RUNWAY, json={"duration": f"{LONG} weeks"})
    runway = client.put(RUNWAY, json={"duration": f"{'9' * 30} weeks"})
    skill = f'{{"skill_id": {"9" * 30}, "level": "Beginner", "years": 1}}'
    skills = client.post(CONFIRM, content=f'{{"skills": [{skill}]}}', headers=JSON)

    assert {r.status_code for r in (long_text, runway, skills)} == {422}
    assert "up to 5 years" in runway.text
    assert "Exceeds the limit" not in long_text.text  # Python's own words


def test_an_address_with_such_a_number_is_refused(client: TestClient) -> None:
    create_developer(client)

    assert client.get(f"/api/v1/roadmaps/{LONG}").status_code == 422


def test_an_api_body_with_such_a_number_is_refused(client: TestClient) -> None:
    create_developer(client)
    body = f'{{"skill_id": {LONG}, "level": "Beginner", "years": 1}}'

    refused = client.post(SKILLS, content=body, headers=JSON)

    assert refused.status_code == 400
    assert refused.headers["Content-Type"] == "application/problem+json"


def spelled(charset: str, media_type: str = "multipart/form-data") -> dict[str, object]:
    """A multipart form whose encoding can spell half of a surrogate pair."""
    part = '--b\r\nContent-Disposition: form-data; name="goal"\r\n\r\n\\ud800\r\n--b--\r\n'
    kind = f"{media_type}; boundary=b; charset={charset}"
    return {"content": part.encode(), "headers": {"Content-Type": kind}}


@pytest.mark.parametrize("media_type", ["multipart/form-data", "MULTIPART/FORM-DATA"])
@pytest.mark.parametrize("path", ["roadmaps/free-text", "roadmaps/1/path/enrichment"])
def test_a_form_in_place_of_json_is_refused_before_any_ai_call(
    client: TestClient, path: str, media_type: str
) -> None:
    open_python_backend(client)
    model = FakeChatModel()
    use_chat_models(client, model)

    form = spelled("unicode_escape", media_type)
    refused = client.post(f"/api/v1/{path}", **form)  # pyright: ignore[reportArgumentType]

    assert refused.status_code == 422
    assert model.received == []


def test_a_form_in_an_encoding_that_decodes_nothing_is_refused(client: TestClient) -> None:
    create_developer(client)

    refused = client.put(RUNWAY, **spelled("undefined"))  # pyright: ignore[reportArgumentType]

    assert refused.status_code == 400
