"""CSRF protection (#21, D18): every state-changing request carries the session's token."""

import re
from typing import cast

import pytest
from fastapi import FastAPI
from pydantic import BaseModel, SecretStr
from sqlmodel import Session, SQLModel, select

from app.config import Settings
from app.csrf import FIELD_NAME, HEADER_NAME, SAFE_METHODS
from app.main import create_app
from app.models import Developer
from tests.acceptance.test_cap_gap import DOCKER
from tests.acceptance.test_cap_path import open_python_backend, path_of
from tests.acceptance.test_cap_profile import DEVELOPERS, SESSION, signed_in
from tests.conftest import FAKE_SESSION_KEY, CsrfTestClient, isolated_settings

ADA = {"display_name": "Ada", "email": "ada@example.com"}


def test_a_visitor_gets_a_token_before_any_session_exists(bare_client: CsrfTestClient) -> None:
    token = bare_client.get(SESSION).json()["csrf_token"]

    assert len(token) >= 32
    assert bare_client.get(SESSION).json()["csrf_token"] == token  # stable within a session


def api_routes(*, mutating: bool) -> list[tuple[str, str]]:
    """(METHOD, path) of the app's routes, from its public OpenAPI schema: the mutating
    ones, or the safe reads. A route with `include_in_schema=False` is not listed here and
    would need an explicit entry."""
    schema = create_app(isolated_settings(session_secret=SecretStr(FAKE_SESSION_KEY))).openapi()
    return sorted(
        (method.upper(), path)
        for path, operations in schema["paths"].items()
        for method in operations
        if (method.upper() not in SAFE_METHODS) is mutating
    )


MUTATING_ROUTES = api_routes(mutating=True)
READ_ROUTES = api_routes(mutating=False)


def concrete(path: str) -> str:
    return re.sub(r"\{[^}]+\}", "1", path)


def test_the_app_has_mutating_routes_to_check() -> None:
    assert ("POST", "/api/v1/developers") in MUTATING_ROUTES
    assert ("DELETE", "/api/v1/profile/skills/{profile_skill_id}") in MUTATING_ROUTES
    assert ("POST", "/account/sign-out-everywhere") in MUTATING_ROUTES
    assert len(MUTATING_ROUTES) >= 15


@pytest.mark.parametrize("method_path", MUTATING_ROUTES, ids=" ".join)
def test_every_mutating_route_refuses_a_request_without_the_token(
    bare_client: CsrfTestClient, method_path: tuple[str, str]
) -> None:
    method, path = method_path
    bare_client.session_token()  # a session with a token exists; the request just does not send it

    response = bare_client.request(method, concrete(path), follow_redirects=False)

    assert response.status_code == 403


@pytest.mark.parametrize("method_path", MUTATING_ROUTES, ids=" ".join)
def test_every_mutating_route_refuses_a_wrong_token(
    bare_client: CsrfTestClient, method_path: tuple[str, str]
) -> None:
    method, path = method_path
    bare_client.session_token()

    response = bare_client.request(
        method,
        concrete(path),
        headers={HEADER_NAME: "not-the-token"},
        data={FIELD_NAME: "not-the-token"},
        follow_redirects=False,
    )

    assert response.status_code == 403


@pytest.mark.parametrize("method_path", MUTATING_ROUTES, ids=" ".join)
def test_every_mutating_route_gets_past_the_check_with_the_token(
    client: CsrfTestClient, method_path: tuple[str, str]
) -> None:
    method, path = method_path

    response = client.request(method, concrete(path), follow_redirects=False)

    assert response.status_code != 403
    assert response.status_code < 500


def test_valid_requests_with_the_token_succeed(client: CsrfTestClient) -> None:
    """Real requests with valid data, one per route that can be driven from a seeded
    roadmap. The others are covered by the flows of the other acceptance tests."""
    roadmap = open_python_backend(client)
    api = "/api/v1"
    elixir = {"name": "Elixir", "level": "Beginner", "years": 1}
    requests: list[tuple[str, str, dict[str, object], int]] = [
        ("POST", f"{api}/profile/custom-skills", elixir, 201),
        ("PUT", f"{api}/profile/skills/1", {"level": "Expert", "years": 5}, 200),
        ("POST", f"{roadmap}/gap/exclusions", {"skill_id": DOCKER}, 200),
        ("POST", f"{roadmap}/gap/additions", {"name": "Zig", "level": "Beginner"}, 200),
        ("POST", f"{api}/goal-questions", {"template_id": "ai-engineer"}, 200),
        ("POST", f"{api}/roadmaps", {"template_id": "ai-engineer", "hours_per_week": 5}, 201),
        ("POST", f"{roadmap}/activation", {}, 200),
        ("POST", DEVELOPERS, {"display_name": "Bo", "email": "bo@example.com"}, 201),
        ("PUT", f"{SESSION}/developer", {"developer_id": 1}, 200),
        ("DELETE", f"{api}/profile/skills/1", {}, 204),
    ]

    for method, path, body, expected in requests:
        response = client.request(method, path, json=body)
        assert response.status_code == expected, f"{method} {path}: {response.status_code}"


def test_a_route_added_later_is_protected_without_further_work(
    bare_client: CsrfTestClient,
) -> None:
    app = cast(FastAPI, bare_client.app)

    @app.post("/added-later")
    def added_later() -> dict[str, str]:  # pyright: ignore[reportUnusedFunction]
        return {"changed": "yes"}

    token = bare_client.session_token()
    assert bare_client.post("/added-later").status_code == 403
    assert bare_client.post("/added-later", headers={HEADER_NAME: token}).status_code == 200


class Note(BaseModel):
    text: str


def test_a_json_route_is_checked_through_the_header_and_still_reads_its_body(
    bare_client: CsrfTestClient,
) -> None:
    app = cast(FastAPI, bare_client.app)

    @app.post("/notes")
    def add_note(note: Note) -> Note:  # pyright: ignore[reportUnusedFunction]
        return note

    token = bare_client.session_token()

    refused = bare_client.post("/notes", json={"text": "hi"})
    accepted = bare_client.post("/notes", json={"text": "hi"}, headers={HEADER_NAME: token})

    assert refused.status_code == 403
    assert accepted.status_code == 200
    assert accepted.json() == {"text": "hi"}


@pytest.mark.parametrize("path", [path for _, path in READ_ROUTES], ids=str)
def test_no_read_route_declares_a_request_body(path: str) -> None:
    schema = create_app(isolated_settings(session_secret=SecretStr(FAKE_SESSION_KEY))).openapi()

    assert "requestBody" not in schema["paths"][path]["get"]


def test_the_check_adds_no_parameter_to_the_documented_routes() -> None:
    schema = create_app(isolated_settings(session_secret=SecretStr(FAKE_SESSION_KEY))).openapi()

    parameters = {
        parameter["name"]
        for operations in schema["paths"].values()
        for operation in operations.values()
        for parameter in operation.get("parameters", [])
    }
    assert HEADER_NAME.lower() not in {name.lower() for name in parameters}


# --- A form that leaves the website, such as the one to sign out, sends the token as a field ---


@pytest.fixture
def form_client(bare_client: CsrfTestClient) -> CsrfTestClient:
    """A client of an app with a form route, `/leave`."""

    @cast(FastAPI, bare_client.app).post("/leave")
    def leave() -> dict[str, str]:  # pyright: ignore[reportUnusedFunction]
        return {"left": "yes"}

    return bare_client


def test_the_token_comes_from_a_form_field_too(form_client: CsrfTestClient) -> None:
    token = form_client.session_token()

    assert form_client.post("/leave", data={FIELD_NAME: token}).status_code == 200
    assert form_client.post("/leave", data={FIELD_NAME: "not-the-token"}).status_code == 403


def test_the_case_of_the_content_type_does_not_hide_the_form_field(
    form_client: CsrfTestClient,
) -> None:
    response = form_client.post(
        "/leave",
        content=f"{FIELD_NAME}={form_client.session_token()}",
        headers={"Content-Type": "Application/X-WWW-Form-Urlencoded"},
    )

    assert response.status_code == 200


def test_a_multipart_form_field_works_and_a_file_upload_is_not_a_token(
    form_client: CsrfTestClient,
) -> None:
    token = form_client.session_token()

    field = form_client.post("/leave", data={FIELD_NAME: token}, files={"unused": ("a.txt", b"x")})
    upload = form_client.post("/leave", files={FIELD_NAME: ("token.txt", token.encode())})

    assert field.status_code == 200
    assert upload.status_code == 403


def test_creating_the_first_developer_without_the_token_changes_nothing(
    bare_client: CsrfTestClient,
) -> None:
    response = bare_client.post(DEVELOPERS, json=ADA)

    assert response.status_code == 403
    with Session(cast(FastAPI, bare_client.app).state.engine) as session:
        assert session.exec(select(Developer)).all() == []
    assert signed_in(bare_client) is None


def test_a_token_from_another_session_is_refused(
    client: CsrfTestClient, settings: Settings
) -> None:
    with CsrfTestClient(create_app(settings)) as other:
        other_token = other.session_token()
    client.session_token()

    response = client.post(DEVELOPERS, json=ADA, headers={HEADER_NAME: other_token})

    assert response.status_code == 403


DERIVED_TABLES = {"path_version", "step", "path_change"}
"""Computed from what the developer entered (D5): a page view may add rows here."""


def snapshot(client: CsrfTestClient) -> dict[str, list[tuple[object, ...]]]:
    engine = cast(FastAPI, client.app).state.engine
    with Session(engine) as session:
        return {
            name: [tuple(row) for row in session.connection().execute(table.select())]
            for name, table in SQLModel.metadata.tables.items()
        }


@pytest.mark.parametrize("path", [path for _, path in READ_ROUTES])
def test_a_get_request_never_acts_on_input_and_only_adds_derived_state(
    client: CsrfTestClient, path: str
) -> None:
    """Not "GET changes nothing": viewing a roadmap re-plans it when the profile changed and
    may store a new path version (D5). That is derived state; what the developer entered
    (profile, goals, adjustments, progress, evidence) and old versions never change."""
    roadmap = open_python_backend(client)
    roadmap_id = roadmap.rsplit("/", 1)[1]
    before = snapshot(client)
    url = re.sub(r"\{roadmap_id\}", roadmap_id, path)
    url = concrete(url)
    junk = "?template_id=ai-engineer&skill_id=1&custom_skill_id=1&username=x&hours_per_week=1"

    client.get(url + junk)
    client.get(url + junk)

    after = snapshot(client)
    for table, rows in before.items():
        if table in DERIVED_TABLES:
            assert all(row in after[table] for row in rows), f"{path} changed a stored {table}"
        else:
            assert after[table] == rows, f"{path} changed {table}"


def test_viewing_an_up_to_date_roadmap_stores_nothing(client: CsrfTestClient) -> None:
    roadmap = open_python_backend(client)
    before = snapshot(client)

    path_of(client, roadmap)
    path_of(client, roadmap)

    assert snapshot(client) == before
