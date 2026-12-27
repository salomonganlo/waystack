"""JSON API: the session, the profile picker and the website's header (#298)."""

from datetime import date
from typing import Any, cast

import pytest
from fastapi import FastAPI, Request
from fastapi.testclient import TestClient

from app.csrf import HEADER_NAME
from app.domain.profile import MAX_DISPLAY_NAME
from tests.acceptance.test_cap_path import open_python_backend
from tests.acceptance.test_cap_profile import create_developer
from tests.conftest import CsrfTestClient
from tests.hosted import ADA, FakeSignInService, hosted_app, hosted_browser, sign_in

SESSION = "/api/v1/session"
CHOSEN = "/api/v1/session/developer"
DEVELOPERS = "/api/v1/developers"
MAYA = {"display_name": "Maya Example", "email": "maya@example.com"}
LEO = {"display_name": "Leo Example", "email": "leo@example.com"}


def new_developer(client: TestClient, person: dict[str, str]) -> dict[str, Any]:
    created = client.post(DEVELOPERS, json=person)
    assert created.status_code == 201, created.text
    return created.json()


# --- The session -----------------------------------------------------------------------------


def test_a_new_visitor_gets_a_session_that_opens_nothing_and_its_token(
    bare_client: CsrfTestClient,
) -> None:
    session = bare_client.get(SESSION).json()

    assert session | {"csrf_token": ""} == {
        "mode": "local",
        "csrf_token": "",
        "opens": "nothing",
        "developer": None,
    }
    token = {HEADER_NAME: session["csrf_token"]}
    assert bare_client.post(DEVELOPERS, json=MAYA, headers=token).status_code == 201
    assert bare_client.get(SESSION).json()["csrf_token"] == session["csrf_token"]


def test_the_website_and_the_pages_share_one_session(client: CsrfTestClient) -> None:
    create_developer(client)

    session = client.get(SESSION).json()

    assert session["opens"] == "everything"
    assert session["developer"]["display_name"] == "Ada Example"
    assert session["csrf_token"] == client.page_token()


@pytest.mark.parametrize("method_path", [("GET", SESSION), ("GET", DEVELOPERS), ("DELETE", CHOSEN)])
def test_a_request_with_a_token_is_never_answered_from_the_cookie(
    client: CsrfTestClient, method_path: tuple[str, str]
) -> None:
    create_developer(client)

    refused = client.request(*method_path, headers={"Authorization": "Bearer x"})

    assert refused.status_code == 401
    assert client.get(SESSION).json()["opens"] == "everything"


# --- The profile picker ----------------------------------------------------------------------


def test_a_developer_is_created_and_signed_in(client: TestClient) -> None:
    maya = new_developer(client, {"display_name": "  Maya Example ", "email": "MAYA@example.com"})

    assert maya == {"id": maya["id"], **MAYA}
    assert client.get(SESSION).json()["developer"] == {
        "id": maya["id"],
        "display_name": "Maya Example",
    }


def test_a_developer_is_listed_chosen_and_left(client: CsrfTestClient) -> None:
    maya, leo = new_developer(client, MAYA), new_developer(client, LEO)
    token = client.get(SESSION).json()["csrf_token"]
    assert client.get(DEVELOPERS).json() == [leo, maya]  # by name

    assert client.delete(CHOSEN).status_code == 204
    left = client.get(SESSION).json()
    chosen = client.put(CHOSEN, json={"developer_id": maya["id"]})

    assert (left["opens"], left["developer"]) == ("nothing", None)
    assert left["csrf_token"] == token  # a page still open can post
    assert chosen.json() == {"id": maya["id"], "display_name": "Maya Example"}
    assert client.get("/api/v1/header").json()["display_name"] == "Maya Example"


@pytest.mark.parametrize(
    ("changes", "field", "message"),
    [
        ({"display_name": " "}, "display_name", "Display name is required."),
        (
            {"display_name": "x" * (MAX_DISPLAY_NAME + 1)},
            "display_name",
            f"Display name must be {MAX_DISPLAY_NAME} characters or fewer.",
        ),
        ({"email": "not-an-email"}, "email", "Enter a valid email address."),
        (
            {"email": "Maya@example.com"},
            "email",
            "A profile with the email maya@example.com already exists: pick it from the list.",
        ),
    ],
)
def test_a_refused_new_developer_says_which_field_is_wrong(
    client: TestClient, changes: dict[str, str], field: str, message: str
) -> None:
    new_developer(client, MAYA)
    client.delete(CHOSEN)

    refused = client.post(DEVELOPERS, json={**LEO, **changes})

    assert refused.status_code == 422
    assert refused.json()["errors"] == [{"location": f"body.{field}", "message": message}]
    assert len(client.get(DEVELOPERS).json()) == 1
    assert client.get(SESSION).json()["developer"] is None


def test_an_unknown_developer_is_not_found_and_changes_nothing(client: TestClient) -> None:
    maya = new_developer(client, MAYA)

    assert client.put(CHOSEN, json={"developer_id": 999}).status_code == 404
    assert client.put(CHOSEN, json={"developer_id": 2**40}).status_code == 422
    assert client.get(SESSION).json()["developer"]["id"] == maya["id"]


@pytest.mark.parametrize(
    ("method", "path", "body"),
    [
        ("POST", DEVELOPERS, LEO),
        ("PUT", CHOSEN, {"developer_id": 1}),
        ("DELETE", CHOSEN, None),
    ],
)
def test_a_change_without_the_token_is_refused(
    bare_client: CsrfTestClient, method: str, path: str, body: object
) -> None:
    token = {HEADER_NAME: bare_client.get(SESSION).json()["csrf_token"]}
    bare_client.post(DEVELOPERS, json=MAYA, headers=token)

    refused = bare_client.request(method, path, json=body)

    assert refused.status_code == 403
    assert refused.json()["type"] == "urn:waystack:problem:invalid-csrf-token"
    assert bare_client.get(SESSION).json()["developer"]["display_name"] == "Maya Example"
    assert len(bare_client.get(DEVELOPERS).json()) == 1


def test_a_notice_kept_for_one_developer_never_reaches_the_next(client: CsrfTestClient) -> None:
    """The pages keep a model switch notice in the session until the next page (#207)."""

    def keep_a_notice(request: Request) -> None:
        request.session["model_switch_flash"] = "Kept for Maya."

    cast(FastAPI, client.app).add_api_route("/keep", keep_a_notice)
    new_developer(client, MAYA)
    client.get("/keep")
    assert "Kept for Maya." in client.get("/profile").text  # and then it is gone

    client.get("/keep")
    client.delete(CHOSEN)
    new_developer(client, LEO)

    assert "Kept for Maya." not in client.get("/profile").text


# --- The hosted site -------------------------------------------------------------------------


def test_the_hosted_site_has_no_profile_picker(database_url: str) -> None:
    service = FakeSignInService()
    with hosted_browser(hosted_app(database_url, service)) as site:
        for signed_in in (False, True):
            if signed_in:
                sign_in(site, service)
            token = {HEADER_NAME: site.get(SESSION).json()["csrf_token"]}
            for method, path in [
                ("GET", DEVELOPERS),
                ("POST", DEVELOPERS),
                ("PUT", CHOSEN),
                ("DELETE", CHOSEN),
            ]:
                answer = site.request(method, path, json=LEO, headers=token)
                assert answer.status_code == 404, f"{method} {path}"
                assert answer.headers["content-type"] == "application/problem+json"


def test_the_hosted_session_says_what_it_opens(database_url: str) -> None:
    service = FakeSignInService()
    with hosted_browser(hosted_app(database_url, service)) as site:
        out = site.get(SESSION).json()
        sign_in(site, service)
        signed_in = site.get(SESSION).json()
        # A new account could not have this email, so the session only opens "Your account".
        sign_in(site, service, {**ADA, "email_verified": False})
        limited = site.get(SESSION).json()

    assert (out["mode"], out["opens"], out["developer"]) == ("hosted", "nothing", None)
    assert signed_in["opens"] == "everything"
    assert limited["opens"] == "account"
    assert limited["developer"] == signed_in["developer"]
    assert limited["developer"]["display_name"] == "Ada Example"


# --- The header ------------------------------------------------------------------------------


def test_the_header_of_a_new_developer_is_almost_empty(client: TestClient) -> None:
    new_developer(client, MAYA)

    assert client.get("/api/v1/header").json() == {
        "display_name": "Maya Example",
        "active_roadmap": None,
        "deadline": None,
        "has_skills": False,
    }


def test_the_header_shows_what_the_pages_header_shows(client: TestClient, today: date) -> None:
    roadmap = open_python_backend(client)
    client.put("/api/v1/profile/runway", json={"duration": "6 months"})

    header = client.get("/api/v1/header").json()
    page = client.get("/profile").text

    assert header["active_roadmap"] == {
        "id": int(roadmap.rpartition("/")[2]),
        "goal": "Python backend",
    }
    assert header["has_skills"]
    deadline = header["deadline"]
    assert f'data-date="{deadline["date"]}"' in page
    assert f'data-weeks-left="{deadline["weeks_left"]}"' in page
    assert f'data-on-track="{"yes" if deadline["on_track"] else "no"}"' in page


def test_without_a_roadmap_the_deadline_is_the_runways_end(client: TestClient, today: date) -> None:
    new_developer(client, MAYA)
    client.put("/api/v1/profile/runway", json={"duration": "6 months"})

    deadline = client.get("/api/v1/header").json()["deadline"]

    assert deadline["on_track"] is None
    assert deadline["date"] == client.get("/api/v1/profile/runway").json()["end"]
