"""JSON API: who may call it, and its one documented error shape (#259)."""

from typing import Any, cast

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.csrf import HEADER_NAME
from tests.acceptance.test_cap_gap import PYTHON
from tests.acceptance.test_cap_profile import create_developer
from tests.conftest import CsrfTestClient

PROBLEM_JSON = "application/problem+json"
SKILL = {"skill_id": PYTHON, "level": "Beginner", "years": 1}


def api_operations(client: TestClient) -> dict[tuple[str, str], dict[str, Any]]:
    schema = cast(FastAPI, client.app).openapi()
    return {
        (method.upper(), path): operation
        for path, operations in schema["paths"].items()
        if path.startswith("/api/v1/")
        for method, operation in operations.items()
    }


def test_every_operation_refuses_a_caller_without_a_developer(client: TestClient) -> None:
    operations = api_operations(client)
    assert operations
    for method, path in operations:
        for name in ("{profile_skill_id}", "{roadmap_id}", "{step_id}", "{number}"):
            path = path.replace(name, "1")

        response = client.request(method, path, json={}, follow_redirects=False)

        assert response.status_code == 401, f"{method} {path}"
        assert response.headers["content-type"] == PROBLEM_JSON
        assert response.json()["type"] == "urn:waystack:problem:not-signed-in"
        assert "www-authenticate" in response.headers


def test_a_write_without_the_token_is_refused_and_changes_nothing(
    bare_client: CsrfTestClient,
) -> None:
    token = {HEADER_NAME: bare_client.page_token()}
    form = {"display_name": "Ada", "email": "ada@example.com"}
    bare_client.post("/developers", data=form, headers=token)

    refused = bare_client.post("/api/v1/profile/skills", json=SKILL)

    assert refused.status_code == 403
    assert refused.headers["content-type"] == PROBLEM_JSON
    assert refused.json() == {
        "type": "urn:waystack:problem:invalid-csrf-token",
        "title": "Missing or invalid CSRF token",
        "status": 403,
        "detail": "Missing or invalid CSRF token.",
    }
    assert bare_client.get("/api/v1/profile").json()["skills"] == []


def test_a_json_body_sent_as_plain_text_is_refused(client: TestClient) -> None:
    """What a cross-site form could send without a preflight is not read as JSON."""
    create_developer(client)

    response = client.post(
        "/api/v1/profile/skills",
        content='{"skill_id": 75, "level": "Beginner", "years": 1}',
        headers={"Content-Type": "text/plain"},
    )

    assert response.status_code == 422
    assert client.get("/api/v1/profile").json()["skills"] == []


def test_no_other_origin_is_allowed_to_read_the_api(client: TestClient) -> None:
    create_developer(client)
    origin = {"Origin": "https://attacker.example"}

    read = client.get("/api/v1/profile", headers=origin)
    preflight = client.options(
        "/api/v1/profile/skills", headers={**origin, "Access-Control-Request-Method": "POST"}
    )

    for response in (read, preflight):
        assert not [name for name in response.headers if name.startswith("access-control-")]


@pytest.mark.parametrize(
    ("method", "path", "status", "title"),
    [
        ("GET", "/api/v1/nothing-here", 404, "Not Found"),
        ("DELETE", "/api/v1/profile", 405, "Method Not Allowed"),
    ],
)
def test_an_unknown_route_or_method_answers_the_same_shape(
    client: TestClient, method: str, path: str, status: int, title: str
) -> None:
    response = client.request(method, path)

    assert response.status_code == status
    assert response.headers["content-type"] == PROBLEM_JSON
    assert response.json() == {"type": "about:blank", "title": title, "status": status}


def test_malformed_json_answers_the_same_shape(client: TestClient) -> None:
    create_developer(client)

    response = client.post(
        "/api/v1/profile/skills", content="{", headers={"Content-Type": "application/json"}
    )

    assert response.status_code == 422
    assert response.json()["type"] == "urn:waystack:problem:invalid-request"


def test_an_unexpected_failure_answers_the_same_shape_and_tells_nothing(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    create_developer(client)

    def fail(*args: object) -> None:
        raise RuntimeError("internal words")

    monkeypatch.setattr("app.api.v1.profile.profile_rows", fail)
    quiet = TestClient(cast(FastAPI, client.app), raise_server_exceptions=False)
    quiet.cookies = client.cookies

    response = quiet.get("/api/v1/profile")

    assert response.status_code == 500
    assert response.headers["content-type"] == PROBLEM_JSON
    assert response.json() == {
        "type": "about:blank",
        "title": "Internal Server Error",
        "status": 500,
    }


def test_page_errors_keep_their_own_shape(client: TestClient) -> None:
    create_developer(client)

    missing = client.get("/roadmaps/999")
    invalid = client.get("/roadmaps/0")

    assert (missing.status_code, missing.json()) == (404, {"detail": "No such roadmap."})
    assert invalid.status_code == 422
    assert isinstance(invalid.json()["detail"], list)


def test_every_operation_is_documented_with_its_id_and_problems(client: TestClient) -> None:
    schema = cast(FastAPI, client.app).openapi()
    operations = api_operations(client)

    assert "Problem" in schema["components"]["schemas"]
    ids = [operation["operationId"] for operation in operations.values()]
    assert len(set(ids)) == len(ids)
    for (method, path), operation in operations.items():
        where = f"{method} {path}"
        assert "_api_v1" not in operation["operationId"], where  # chosen, not generated
        assert operation["summary"], where
        assert operation["security"], where
        expected = {"401"} | ({"403"} if method != "GET" else set())
        assert expected <= operation["responses"].keys(), where
        for status, response in operation["responses"].items():
            if status >= "400":
                (media_type,) = response["content"]
                assert media_type == PROBLEM_JSON, where
                assert response["content"][media_type]["schema"] == {
                    "$ref": "#/components/schemas/Problem"
                }
