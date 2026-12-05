"""CSRF protection (#21, D18): every state-changing request carries the session's token."""

import re
from typing import cast

import pytest
from fastapi import FastAPI
from fastapi.routing import iter_route_contexts
from fastapi.testclient import TestClient
from sqlmodel import Session, SQLModel, select

from app.config import Settings
from app.csrf import SAFE_METHODS
from app.csrf_client import CsrfTestClient
from app.main import create_app
from app.models import Developer
from tests.acceptance.test_cap_path import open_python_backend

TOKEN_META = re.compile(r'<meta name="csrf-token" content="([^"]+)"')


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
    assert f'hx-headers=\'{{"X-CSRF-Token": "{token.group(1)}"}}\'' in page


def mutating_routes(app: FastAPI) -> list[tuple[str, str]]:
    """(method, path) of every route that is not a safe read, found from the app itself."""
    return sorted(
        (method, route.path)
        for route in iter_route_contexts(app.routes)
        if route.path and route.methods
        for method in route.methods - SAFE_METHODS
    )


def concrete(path: str) -> str:
    return re.sub(r"\{[^}]+\}", "1", path)


def session_token(client: TestClient) -> str:
    match = TOKEN_META.search(client.get("/").text)
    assert match
    return match.group(1)


def test_the_app_has_mutating_routes_to_check(client: CsrfTestClient) -> None:
    routes = mutating_routes(cast(FastAPI, client.app))

    assert ("POST", "/developers") in routes
    assert ("DELETE", "/profile/skills/{row_id}") in routes
    assert len(routes) >= 15


@pytest.mark.parametrize("method_path", mutating_routes(create_app()), ids=" ".join)
def test_every_mutating_route_refuses_a_request_without_the_token(
    client: CsrfTestClient, method_path: tuple[str, str]
) -> None:
    method, path = method_path
    session_token(client)  # a session with a token exists; the request just does not send it
    client.send_token = False

    response = client.request(method, concrete(path), follow_redirects=False)

    assert response.status_code == 403


@pytest.mark.parametrize("method_path", mutating_routes(create_app()), ids=" ".join)
def test_every_mutating_route_refuses_a_wrong_token(
    client: CsrfTestClient, method_path: tuple[str, str]
) -> None:
    method, path = method_path
    session_token(client)

    response = client.request(
        method,
        concrete(path),
        headers={"X-CSRF-Token": "not-the-token"},
        data={"csrf_token": "not-the-token"},
        follow_redirects=False,
    )

    assert response.status_code == 403


@pytest.mark.parametrize("method_path", mutating_routes(create_app()), ids=" ".join)
def test_every_mutating_route_accepts_the_token(
    client: CsrfTestClient, method_path: tuple[str, str]
) -> None:
    method, path = method_path
    token = session_token(client)

    response = client.request(
        method, concrete(path), headers={"X-CSRF-Token": token}, follow_redirects=False
    )

    assert response.status_code != 403


def test_a_route_added_later_is_protected_without_further_work(client: CsrfTestClient) -> None:
    app = cast(FastAPI, client.app)

    @app.post("/added-later")
    def added_later() -> dict[str, str]:  # pyright: ignore[reportUnusedFunction]
        return {"changed": "yes"}

    token = session_token(client)
    client.send_token = False
    assert client.post("/added-later").status_code == 403
    assert client.post("/added-later", headers={"X-CSRF-Token": token}).status_code == 200


def test_the_token_comes_from_a_form_field_too(client: CsrfTestClient) -> None:
    token = session_token(client)

    response = client.post(
        "/developers",
        data={"csrf_token": token, "display_name": "Ada", "email": "ada@example.com"},
        follow_redirects=False,
    )

    assert response.status_code == 303


def test_creating_the_first_developer_without_the_token_changes_nothing(
    client: CsrfTestClient,
) -> None:
    form = {"display_name": "Ada", "email": "ada@example.com"}
    client.send_token = False

    response = client.post("/developers", data=form, follow_redirects=False)

    assert response.status_code == 403
    with Session(cast(FastAPI, client.app).state.engine) as session:
        assert session.exec(select(Developer)).all() == []
    assert client.get("/profile", follow_redirects=False).status_code == 303  # not signed in


def test_a_token_from_another_session_is_refused(
    client: CsrfTestClient, settings: Settings
) -> None:
    with CsrfTestClient(create_app(settings)) as other:
        other_token = session_token(other)
    session_token(client)

    response = client.post(
        "/developers",
        data={"display_name": "Ada", "email": "ada@example.com"},
        headers={"X-CSRF-Token": other_token},
    )

    assert response.status_code == 403


PLAIN_FORM = re.compile(r'<form\b[^>]*\bmethod="post"[^>]*>(.*?)</form>', re.DOTALL)


def test_every_plain_form_carries_the_token_as_a_hidden_field(client: CsrfTestClient) -> None:
    roadmap = open_python_backend(client)
    follow_up_form = client.post(
        "/roadmaps/questions", data={"template_id": "ai-engineer"}, headers={"HX-Request": "true"}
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
            assert f'<input type="hidden" name="csrf_token" value="{token}">' in body, name


DERIVED_TABLES = {"path_version", "step", "path_change"}
"""Computed from what the developer entered (D5): a page view may add rows here."""


def snapshot(client: CsrfTestClient) -> dict[str, list[tuple[object, ...]]]:
    engine = cast(FastAPI, client.app).state.engine
    with Session(engine) as session:
        return {
            name: [tuple(row) for row in session.connection().execute(table.select())]
            for name, table in SQLModel.metadata.tables.items()
        }


def readable_routes(app: FastAPI) -> list[str]:
    return sorted(
        route.path
        for route in iter_route_contexts(app.routes)
        if route.path and route.methods and "GET" in route.methods
    )


@pytest.mark.parametrize("path", readable_routes(create_app()))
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
