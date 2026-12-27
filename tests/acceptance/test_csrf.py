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
from tests.acceptance.test_cap_path import open_python_backend
from tests.conftest import FAKE_SESSION_KEY, TOKEN_META, CsrfTestClient, isolated_settings

HTMX = {"HX-Request": "true"}


def test_the_picker_page_issues_a_token_before_any_session_exists(client: CsrfTestClient) -> None:
    page = client.get("/")

    match = TOKEN_META.search(page.text)
    assert match, "the layout must carry the token for scripts and tests"
    assert len(match.group(1)) >= 32
    again = TOKEN_META.search(client.get("/").text)
    assert again and again.group(1) == match.group(1)  # stable within a session


def test_htmx_requests_send_the_token_as_a_header_set_once_in_the_layout(
    client: CsrfTestClient,
) -> None:
    page = client.get("/").text
    token = TOKEN_META.search(page)
    assert token
    assert f'hx-headers=\'{{"{HEADER_NAME}": "{token.group(1)}"}}\'' in page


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


def session_token(client: CsrfTestClient) -> str:
    match = TOKEN_META.search(client.get("/").text)
    assert match
    return match.group(1)


def test_the_app_has_mutating_routes_to_check() -> None:
    assert ("POST", "/developers") in MUTATING_ROUTES
    assert ("DELETE", "/profile/skills/{row_id}") in MUTATING_ROUTES
    assert len(MUTATING_ROUTES) >= 15


@pytest.mark.parametrize("method_path", MUTATING_ROUTES, ids=" ".join)
def test_every_mutating_route_refuses_a_request_without_the_token(
    bare_client: CsrfTestClient, method_path: tuple[str, str]
) -> None:
    method, path = method_path
    session_token(bare_client)  # a session with a token exists; the request just does not send it

    response = bare_client.request(method, concrete(path), follow_redirects=False)

    assert response.status_code == 403


@pytest.mark.parametrize("method_path", MUTATING_ROUTES, ids=" ".join)
def test_every_mutating_route_refuses_a_wrong_token(
    bare_client: CsrfTestClient, method_path: tuple[str, str]
) -> None:
    method, path = method_path
    session_token(bare_client)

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
    requests: list[tuple[str, str, dict[str, str], int]] = [
        (
            "POST",
            "/profile/custom-skills",
            {"name": "Elixir", "level": "Beginner", "years": "1"},
            200,
        ),
        ("PUT", "/profile/skills/1", {"level": "Expert", "years": "5"}, 200),
        ("POST", f"{roadmap}/exclusions", {"skill_id": str(DOCKER)}, 200),
        ("POST", f"{roadmap}/additions", {"name": "Zig", "level": "Beginner"}, 200),
        ("POST", "/roadmaps/questions", {"template_id": "ai-engineer"}, 200),
        ("POST", "/roadmaps", {"template_id": "ai-engineer", "hours_per_week": "5"}, 200),
        ("POST", f"{roadmap}/activation", {}, 200),
        ("POST", "/developers", {"display_name": "Bo", "email": "bo@example.com"}, 303),
        ("POST", "/developers/1/select", {}, 303),
        ("DELETE", "/profile/skills/1", {}, 200),
    ]

    for method, path, data, expected in requests:
        response = client.request(method, path, data=data, headers=HTMX, follow_redirects=False)
        assert response.status_code == expected, f"{method} {path}: {response.status_code}"


def test_a_route_added_later_is_protected_without_further_work(
    bare_client: CsrfTestClient,
) -> None:
    app = cast(FastAPI, bare_client.app)

    @app.post("/added-later")
    def added_later() -> dict[str, str]:  # pyright: ignore[reportUnusedFunction]
        return {"changed": "yes"}

    token = session_token(bare_client)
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

    token = session_token(bare_client)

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


def test_the_token_comes_from_a_form_field_too(bare_client: CsrfTestClient) -> None:
    token = session_token(bare_client)

    response = bare_client.post(
        "/developers",
        data={FIELD_NAME: token, "display_name": "Ada", "email": "ada@example.com"},
        follow_redirects=False,
    )

    assert response.status_code == 303


def test_the_case_of_the_content_type_does_not_hide_the_form_field(
    bare_client: CsrfTestClient,
) -> None:
    body = f"display_name=Kim&email=kim%40example.com&{FIELD_NAME}={session_token(bare_client)}"

    created = bare_client.post(
        "/developers",
        content=body,
        headers={"Content-Type": "Application/X-WWW-Form-Urlencoded"},
        follow_redirects=False,
    )

    assert created.status_code == 303


def test_a_multipart_form_field_works_and_a_file_upload_is_not_a_token(
    bare_client: CsrfTestClient,
) -> None:
    token = session_token(bare_client)
    form = {"display_name": "Ada", "email": "ada@example.com"}

    field = bare_client.post(
        "/developers",
        data=form | {FIELD_NAME: token},
        files={"unused": ("a.txt", b"x")},
        follow_redirects=False,
    )
    upload = bare_client.post(
        "/developers",
        data=form,
        files={FIELD_NAME: ("token.txt", token.encode())},
        follow_redirects=False,
    )

    assert field.status_code == 303
    assert upload.status_code == 403


def test_a_refused_htmx_request_asks_the_page_to_reload_for_a_fresh_token(
    bare_client: CsrfTestClient,
) -> None:
    session_token(bare_client)

    htmx = bare_client.post("/profile/custom-skills", headers=HTMX)
    plain = bare_client.post("/profile/custom-skills")

    assert htmx.status_code == 403
    assert htmx.headers["HX-Refresh"] == "true"
    assert plain.status_code == 403
    assert "HX-Refresh" not in plain.headers


def test_creating_the_first_developer_without_the_token_changes_nothing(
    bare_client: CsrfTestClient,
) -> None:
    form = {"display_name": "Ada", "email": "ada@example.com"}

    response = bare_client.post("/developers", data=form, follow_redirects=False)

    assert response.status_code == 403
    with Session(cast(FastAPI, bare_client.app).state.engine) as session:
        assert session.exec(select(Developer)).all() == []
    assert bare_client.get("/profile", follow_redirects=False).status_code == 303  # not signed in


def test_a_token_from_another_session_is_refused(
    client: CsrfTestClient, settings: Settings
) -> None:
    with CsrfTestClient(create_app(settings)) as other:
        other_token = session_token(other)
    session_token(client)

    response = client.post(
        "/developers",
        data={"display_name": "Ada", "email": "ada@example.com"},
        headers={HEADER_NAME: other_token},
    )

    assert response.status_code == 403


PLAIN_FORM = re.compile(r'<form\b[^>]*\bmethod="post"[^>]*>(.*?)</form>', re.DOTALL)


def test_every_plain_form_carries_the_token_as_a_hidden_field(client: CsrfTestClient) -> None:
    roadmap = open_python_backend(client)
    follow_up_form = client.post(
        "/roadmaps/questions", data={"template_id": "ai-engineer"}, headers=HTMX
    ).text
    client.post("/roadmaps", data={"template_id": "ai-engineer", "hours_per_week": "5"})
    pages = {
        "profile": client.get("/profile").text,
        "new goal": client.get("/roadmaps/new").text,
        "roadmap": client.get(roadmap).text,
        "follow-up form": follow_up_form,
    }
    signed_in_token = client.page_token()
    client.cookies.clear()  # signed out: the picker lists the profile and offers a new one
    pages["picker"] = client.get("/").text

    for name, html in pages.items():
        found = TOKEN_META.search(html)  # a partial has none: it belongs to the signed-in session
        token = found.group(1) if found else signed_in_token
        forms = PLAIN_FORM.findall(html)
        assert forms or name == "profile", f"the {name} page shows no plain form"
        for body in forms:
            assert f'<input type="hidden" name="{FIELD_NAME}" value="{token}">' in body, name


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

    client.get(roadmap)
    client.get(roadmap)

    assert snapshot(client) == before
