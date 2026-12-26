"""Numbers of thousands of digits and invalid characters are refused with a clear error, on the
pages and in the JSON API, and never fail as a server error (#306)."""

import pytest
from fastapi.testclient import TestClient

from app.api.roadmaps import BUFFER_ERROR
from app.domain.market import MINIMUM_ERROR
from app.form_text import INVALID_TEXT
from app.gap_changes import NOT_IN_GAP
from tests.acceptance.test_cap_path import open_python_backend
from tests.acceptance.test_cap_profile import HTMX, create_developer
from tests.conftest import FakeChatModel, use_chat_models

LONG = "9" * 5000  # more digits than Python converts
PROBLEM_JSON = "application/problem+json"


@pytest.mark.parametrize("number", [LONG, "9" * 30], ids=["thousands of digits", "30 digits"])
@pytest.mark.parametrize(
    ("path", "field", "error"),
    [
        ("buffer", "buffer_weeks", BUFFER_ERROR),
        ("market-minimum", "minimum", MINIMUM_ERROR),
        ("exclusions", "skill_id", NOT_IN_GAP),
        ("exclusions", "custom_skill_id", NOT_IN_GAP),
    ],
)
def test_a_roadmap_form_refuses_a_number_it_cannot_use(
    client: TestClient, path: str, field: str, error: str, number: str
) -> None:
    roadmap = open_python_backend(client)

    refused = client.post(f"{roadmap}/{path}", data={field: number}, headers=HTMX)

    assert refused.status_code == 422
    assert error in refused.text


def test_the_runway_and_the_import_refuse_it_too(client: TestClient) -> None:
    create_developer(client)

    runway = client.post("/profile/runway", data={"duration": f"{LONG} weeks"}, headers=HTMX)
    entry = {"key": f"id:{LONG}", "level": "Beginner", "years": "1", "selected": f"id:{LONG}"}
    skills = client.post("/profile/github-import/confirm-selected", data=entry, headers=HTMX)

    assert (runway.status_code, skills.status_code) == (422, 422)
    assert "up to 5 years" in runway.text
    assert "Exceeds the limit" not in runway.text  # Python's own words


@pytest.mark.parametrize("path", ["/roadmaps", "/api/v1/roadmaps"])
def test_an_address_with_such_a_number_is_refused(client: TestClient, path: str) -> None:
    create_developer(client)

    assert client.get(f"{path}/{LONG}").status_code == 422


def test_an_api_body_with_such_a_number_is_refused(client: TestClient) -> None:
    create_developer(client)
    body = f'{{"skill_id": {LONG}, "level": "Beginner", "years": 1}}'

    refused = client.post(
        "/api/v1/profile/skills", content=body, headers={"Content-Type": "application/json"}
    )

    assert (refused.status_code, refused.headers["Content-Type"]) == (400, PROBLEM_JSON)


def spelled(
    name: str, value: str, charset: str = "unicode_escape", media_type: str = "multipart/form-data"
) -> dict[str, object]:
    """A multipart form whose encoding can spell half of a surrogate pair."""
    part = f'--b\r\nContent-Disposition: form-data; name="{name}"\r\n\r\n{value}\r\n--b--\r\n'
    kind = f"{media_type}; boundary=b; charset={charset}"
    return {"content": part.encode(), "headers": {**HTMX, "Content-Type": kind}}


@pytest.mark.parametrize(
    "path",
    [
        "profile/runway",
        "roadmaps/free-text",
        "roadmaps/1/additions",
        "roadmaps/1/target-companies",
        "roadmaps/1/target-domain",
        "roadmaps/1/versions/1/enrichment",
        "api/v1/profile/skills",
    ],
)
@pytest.mark.parametrize(
    ("name", "value"),
    [("goal_text", r"\ud800"), (r"\ud800", "x")],
    ids=["in a value", "in a name"],
)
def test_a_form_with_half_a_character_is_refused_before_any_ai_call(
    client: TestClient, path: str, name: str, value: str
) -> None:
    open_python_backend(client)
    model = FakeChatModel()
    use_chat_models(client, model)

    refused = client.post(f"/{path}", **spelled(name, value))  # pyright: ignore[reportArgumentType]

    assert refused.status_code == 422
    if not path.startswith("api"):
        assert INVALID_TEXT in refused.text
    assert model.received == []


@pytest.mark.parametrize("media_type", ["Multipart/form-data", "MULTIPART/FORM-DATA"])
def test_the_case_of_the_content_type_does_not_get_a_form_past_the_check(
    client: TestClient, media_type: str
) -> None:
    open_python_backend(client)
    model = FakeChatModel()
    use_chat_models(client, model)

    form = spelled("goal_text", r"\ud800 dev", media_type=media_type)
    refused = client.post("/roadmaps/free-text", **form)  # pyright: ignore[reportArgumentType]

    assert refused.status_code == 422
    assert INVALID_TEXT in refused.text
    assert model.received == []


def test_a_form_in_an_encoding_that_decodes_nothing_is_refused(client: TestClient) -> None:
    create_developer(client)

    form = spelled("duration", "6 months", charset="undefined")
    refused = client.post("/profile/runway", **form)  # pyright: ignore[reportArgumentType]

    assert refused.status_code == 400
