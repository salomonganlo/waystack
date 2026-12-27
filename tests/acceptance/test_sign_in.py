"""Signing in on the hosted site (#260, ADR 0006), attacks on it included. The sign-in service
is invented (`tests/hosted.py`), its tokens are really signed."""

import json
import re
import time
from base64 import b64decode, b64encode
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from typing import Any, cast

import httpx2
import jwt
import pytest
from fastapi import FastAPI
from itsdangerous import TimestampSigner
from sqlmodel import Session, select

from app.api.accounts import Problem
from app.auth.sign_in import MAX_PENDING_SECONDS
from app.config import PROJECT_ROOT, Settings
from app.csrf import FIELD_NAME, HEADER_NAME, SESSION_TOKEN_KEY
from app.domain.profile import MAX_DISPLAY_NAME
from app.main import HOSTED_COOKIE
from app.models import Account, Developer, WebSession
from app.web import PENDING_SIGN_IN_KEY, WEB_SESSION_KEY, get_now
from tests.conftest import CsrfTestClient
from tests.hosted import (
    ADA,
    CLIENT_ID,
    CLIENT_SECRET,
    SITE,
    SITE_NAME,
    FakeSignInService,
    begin,
    hosted_app,
    hosted_browser,
    hosted_settings,
    query_of,
    sign_in,
)
from tests.unit.test_tokens import new_key, public_jwk

BO = {**ADA, "sub": "bo", "name": "Bo Example", "email": "bo@example.com"}
TEMPORARY = "mailinator.com"  # on the list of app/data
EXPIRED = "expired"
UNAVAILABLE = "unavailable"


@pytest.fixture
def service() -> FakeSignInService:
    return FakeSignInService()


@pytest.fixture
def site(database_url: str, service: FakeSignInService) -> Iterator[CsrfTestClient]:
    with hosted_browser(hosted_app(database_url, service)) as browser:
        yield browser


def app_of(site: CsrfTestClient) -> FastAPI:
    return cast(FastAPI, site.app)


def another_browser(site: CsrfTestClient) -> CsrfTestClient:
    browser = hosted_browser(app_of(site))
    browser.portal = site.portal
    return browser


def rows[T](site: CsrfTestClient, table: type[T]) -> list[T]:
    with Session(app_of(site).state.engine) as session:
        return list(session.exec(select(table)).all())


def in_cookie(site: CsrfTestClient) -> dict[str, Any]:
    """What the browser's signed cookie says."""
    cookie = site.cookies.get(HOSTED_COOKIE)
    return json.loads(b64decode(cookie.strip('"').split(".")[0] + "==")) if cookie else {}


def assert_problem(answer: httpx2.Response, name: str) -> None:
    """To the website's page about it, with nothing else in the answer."""
    assert (answer.status_code, answer.text) == (303, "")
    assert answer.headers["Location"] == f"/sign-in-problem/{name}"
    assert answer.headers["Cache-Control"] == "no-store"


def assert_signed_out(site: CsrfTestClient) -> None:
    assert site.get("/api/v1/profile").status_code == 401
    assert site.get("/api/v1/session").json()["opens"] != "everything"


def name_of(site: CsrfTestClient) -> str:
    return site.get("/api/v1/profile").json()["display_name"]


def assert_nobody_signed_in(site: CsrfTestClient) -> None:
    assert rows(site, WebSession) == []
    assert site.get("/api/v1/session").json()["opens"] == "nothing"


def assert_nobody(site: CsrfTestClient) -> None:
    assert_signed_out(site)
    assert rows(site, Developer) == rows(site, Account) == rows(site, WebSession) == []


# --- Signing in ------------------------------------------------------------------------------


def test_nobody_learns_who_has_an_account(site: CsrfTestClient, service: FakeSignInService) -> None:
    sign_in(another_browser(site), service)

    assert site.get("/api/v1/developers").status_code == 404
    session = site.get("/api/v1/session").json()
    assert (session["opens"], session["developer"]) == ("nothing", None)


def test_a_first_sign_in_makes_a_developer_and_an_account(
    site: CsrfTestClient, service: FakeSignInService
) -> None:
    before = datetime.now(UTC)
    answer = sign_in(site, service)

    assert (answer.status_code, answer.headers["Location"]) == (303, "/")
    session = site.get("/api/v1/session").json()
    assert (session["mode"], session["opens"]) == ("hosted", "everything")
    assert site.get("/api/v1/profile").status_code == 200
    (developer,), (account,) = rows(site, Developer), rows(site, Account)
    assert session["developer"] == {"id": developer.id, "display_name": "Ada Example"}
    assert (developer.display_name, developer.email) == ("Ada Example", None)
    assert account.developer_id == developer.id
    assert (account.issuer, account.subject) == (service.issuer, "ada")
    assert account.email == "ada@example.com"
    dates = (account.email_verified_at, account.created_at, account.last_sign_in_at)
    assert all(before <= date <= datetime.now(UTC) for date in (*dates, account.last_active_at))


def test_the_next_sign_in_opens_the_same_developer_and_brings_a_new_email(
    site: CsrfTestClient, service: FakeSignInService
) -> None:
    sign_in(site, service)
    sign_in(another_browser(site), service, {**ADA, "email": "ada.new@example.com", "name": "A"})

    (developer,), (account,) = rows(site, Developer), rows(site, Account)
    assert developer.display_name == "Ada Example"
    assert account.email == "ada.new@example.com"
    assert len(rows(site, WebSession)) == 2  # both browsers stay signed in


def test_the_same_email_with_another_subject_is_another_account(
    site: CsrfTestClient, service: FakeSignInService
) -> None:
    sign_in(site, service)
    sign_in(another_browser(site), service, {**BO, "email": ADA["email"]})

    assert {a.subject for a in rows(site, Account)} == {"ada", "bo"}
    assert len(rows(site, Developer)) == 2


@pytest.mark.parametrize(
    ("name", "stored"),
    [
        (None, "ada"),
        ("  ", "ada"),
        ("Ada\x00\n Example", "Ada Example"),
        ("x" * 500, "x" * MAX_DISPLAY_NAME),
        (42, "ada"),
    ],
    ids=["none", "blank", "unprintable", "long", "a number"],
)
def test_the_name_becomes_one_printable_line(
    site: CsrfTestClient, service: FakeSignInService, name: object, stored: str
) -> None:
    sign_in(site, service, {**ADA, "name": name})

    (developer,) = rows(site, Developer)
    assert developer.display_name == stored


# --- Who gets no account ---------------------------------------------------------------------


@pytest.mark.parametrize(
    "claims",
    [
        {"email": None},
        {"email_verified": False},
        {"email_verified": None},
        {"email_verified": "true"},  # not a boolean: not trusted
        {"email": "not an address"},
        {"email": 42},
        {"email": "\ud800@example.com"},
    ],
    ids=str,
)
def test_without_a_verified_email_there_is_no_account(
    site: CsrfTestClient, service: FakeSignInService, claims: dict[str, Any]
) -> None:
    answer = sign_in(site, service, {**ADA, **claims})

    assert_problem(answer, "no-verified-email")
    assert "Set-Cookie" not in answer.headers
    assert_nobody(site)


@pytest.mark.parametrize("domain", [TEMPORARY, f"box.{TEMPORARY}"])
def test_a_temporary_email_gets_no_account(
    site: CsrfTestClient, service: FakeSignInService, domain: str
) -> None:
    email = f"ada@{domain}"
    answer = sign_in(site, service, {**ADA, "email": email})

    assert_problem(answer, "temporary-email")
    assert "Set-Cookie" not in answer.headers
    assert_nobody(site)


def test_an_account_does_not_change_to_an_email_a_new_one_could_not_have(
    site: CsrfTestClient, service: FakeSignInService
) -> None:
    sign_in(site, service)
    browser = another_browser(site)

    for changed, reason in (
        ({"email": f"ada@{TEMPORARY}"}, "temporary"),
        ({"email_verified": False}, "not verified"),
    ):
        sign_in(browser, service, {**ADA, **changed})
        assert browser.get("/api/v1/session").json()["opens"] == "account"  # nothing else (#262)
        assert browser.get("/api/v1/account").json()["email_refusal"] == reason
        assert_signed_out(browser)
    assert [a.email for a in rows(site, Account)] == ["ada@example.com"]


def test_a_refused_person_can_leave_the_sign_in_service_too(
    site: CsrfTestClient, service: FakeSignInService
) -> None:
    sign_in(site, service, {**ADA, "email_verified": False})

    answer = site.post("/auth/logout", follow_redirects=False)

    assert answer.headers["Location"].startswith(f"{service.issuer}/session/end?")


# --- The cookie and the session --------------------------------------------------------------


def test_the_cookie_is_bound_to_this_host_and_holds_no_token_and_no_id(
    site: CsrfTestClient, service: FakeSignInService
) -> None:
    answer = sign_in(site, service)

    (cookie,) = answer.headers.get_list("set-cookie")
    name, *attributes = [part.strip().lower() for part in cookie.split(";")]
    assert name.startswith("__host-session=")
    assert {"secure", "httponly", "samesite=lax", "path=/"} <= set(attributes)
    assert not any(attribute.startswith("domain") for attribute in attributes)
    assert f"max-age={30 * 24 * 3600}" in attributes
    said = in_cookie(site)
    assert said.keys() == {"web_session"}
    (stored,) = rows(site, WebSession)
    assert said["web_session"] not in str(stored)


def test_nothing_from_before_the_sign_in_lives_on(
    site: CsrfTestClient, service: FakeSignInService
) -> None:
    """Session fixation: whoever knew the cookie or its CSRF token has nothing after it."""
    old_token = site.session_token()
    old_cookie = site.cookies[HOSTED_COOKIE]

    sign_in(site, service)

    refused = site.delete("/api/v1/profile/runway", headers={HEADER_NAME: old_token})
    assert refused.status_code == 403
    thief = another_browser(site)
    thief.cookies.set(HOSTED_COOKIE, old_cookie, domain=SITE_NAME)
    assert_signed_out(thief)


def test_signing_in_again_ends_the_session_before(
    site: CsrfTestClient, service: FakeSignInService
) -> None:
    sign_in(site, service)
    old_cookie = site.cookies[HOSTED_COOKIE]

    sign_in(site, service, BO)

    assert name_of(site) == "Bo Example"
    thief = another_browser(site)
    thief.cookies.set(HOSTED_COOKIE, old_cookie, domain=SITE_NAME)
    assert_signed_out(thief)


def test_a_stolen_cookie_is_worth_nothing_after_the_sign_out(
    site: CsrfTestClient, service: FakeSignInService
) -> None:
    sign_in(site, service)
    thief = another_browser(site)
    thief.cookies.set(HOSTED_COOKIE, site.cookies[HOSTED_COOKIE], domain=SITE_NAME)
    assert thief.get("/api/v1/profile").status_code == 200

    answer = site.post("/auth/logout", follow_redirects=False)

    assert answer.status_code == 303
    assert answer.headers["Location"].startswith(f"{service.issuer}/session/end?")
    assert query_of(answer.headers["Location"]) == {
        "client_id": CLIENT_ID,
        "post_logout_redirect_uri": f"{SITE}/",
    }
    assert rows(site, WebSession) == []
    assert_signed_out(site)
    assert_signed_out(thief)


def test_a_browser_whose_session_ended_elsewhere_forgets_it(
    site: CsrfTestClient, service: FakeSignInService
) -> None:
    """Only the CSRF token and a sign-in under way in another tab stay."""
    sign_in(site, service)
    elsewhere = another_browser(site)
    elsewhere.cookies.set(HOSTED_COOKIE, site.cookies[HOSTED_COOKIE], domain=SITE_NAME)
    elsewhere.post("/auth/logout", follow_redirects=False)
    token, callback = site.session_token(), service.authorize(begin(site), BO)
    assert WEB_SESSION_KEY in in_cookie(site)

    answer = site.get("/account/export", follow_redirects=False)

    assert (answer.status_code, answer.headers["Location"]) == (303, "/")
    assert in_cookie(site).keys() == {SESSION_TOKEN_KEY, PENDING_SIGN_IN_KEY}
    assert site.session_token() == token
    site.get(callback, follow_redirects=False)
    assert name_of(site) == "Bo Example"


def test_no_page_is_kept_for_the_back_button(
    site: CsrfTestClient, service: FakeSignInService
) -> None:
    sign_in(site, service)

    for path in ("/", "/profile", "/api/v1/profile", "/auth/login", "/not-found"):
        assert site.get(path, follow_redirects=False).headers["Cache-Control"] == "no-store"


def test_signing_out_ends_one_browser_only(
    site: CsrfTestClient, service: FakeSignInService
) -> None:
    sign_in(site, service)
    other = another_browser(site)
    sign_in(other, service)

    site.post("/auth/logout", follow_redirects=False)

    assert other.get("/api/v1/profile").status_code == 200


def test_signing_out_needs_the_csrf_token(site: CsrfTestClient, service: FakeSignInService) -> None:
    sign_in(site, service)
    site.send_token = False

    assert_problem(site.post("/auth/logout", follow_redirects=False), "sign-out-refused")
    assert site.get("/auth/logout").status_code == 405
    assert site.get("/api/v1/profile").status_code == 200


def test_a_session_ends_after_14_idle_days_or_30_days(
    site: CsrfTestClient, service: FakeSignInService
) -> None:
    start = datetime.now(UTC)

    def at(days: float) -> int:
        now = start + timedelta(days=days)
        app_of(site).dependency_overrides[get_now] = lambda: now
        return site.get("/api/v1/profile").status_code

    at(0)
    sign_in(site, service)
    assert [at(day) for day in (13.9, 27, 29.9, 30)] == [200, 200, 200, 401]
    at(100)
    sign_in(site, service)
    assert len(rows(site, WebSession)) == 1  # the ended one is gone
    assert at(114) == 401


def test_activity_is_noted_at_most_once_a_day(
    site: CsrfTestClient, service: FakeSignInService
) -> None:
    start = datetime.now(UTC)

    def noted_at(hours: float) -> tuple[datetime, datetime]:
        now = start + timedelta(hours=hours)
        app_of(site).dependency_overrides[get_now] = lambda: now
        assert site.get("/api/v1/profile").status_code == 200
        (account,), (web_session,) = rows(site, Account), rows(site, WebSession)
        return account.last_active_at, web_session.last_used_at

    app_of(site).dependency_overrides[get_now] = lambda: start
    sign_in(site, service)
    assert noted_at(23) == (start, start)
    day_after = start + timedelta(hours=25)
    assert noted_at(25) == (day_after, day_after)
    assert noted_at(30) == (day_after, day_after)
    (account,) = rows(site, Account)
    assert account.last_sign_in_at == start


# --- Attacks on the callback -----------------------------------------------------------------


@pytest.mark.parametrize(
    "claims",
    [
        {"iss": "https://evil.example.com/oidc"},
        {"aud": "another-client"},
        {"aud": [CLIENT_ID, "another-client"]},
        {"azp": "another-client"},
        {"nonce": "of-another-sign-in"},
        {"nonce": None},
        {"exp": 1_000_000_000},
        {"sub": " "},
        {"sub": "x" * 256},
        {"sub": "a\x00da"},
        {"sub": 7},
        {"sub": "\ud800"},  # half a character: it cannot be written as UTF-8
        {"nonce": "\ud800"},
        {"nonce": ["a"]},
        {"iss": ["https://auth.example.com/oidc"]},
        {"iss": {"a": 1}},
        {"aud": {CLIENT_ID: 1}},
        {"aud": [7]},
        {"exp": "soon"},
        {"iat": [1]},
        {"nbf": {"a": 1}},
        {"azp": [CLIENT_ID]},
        {"jti": 7},
    ],
    ids=str,
)
def test_an_id_token_that_is_not_for_this_sign_in_is_refused(
    site: CsrfTestClient, service: FakeSignInService, claims: dict[str, Any]
) -> None:
    service.id_token_claims = claims

    assert_problem(sign_in(site, service), EXPIRED)
    assert_nobody(site)


def test_an_unsigned_id_token_is_refused(site: CsrfTestClient, service: FakeSignInService) -> None:
    address = begin(site)
    now = int(time.time())
    claims = {
        "iss": service.issuer,
        "aud": CLIENT_ID,
        "iat": now,
        "exp": now + 60,
        "nonce": query_of(address)["nonce"],
        **ADA,
    }
    service.id_token = jwt.encode(claims, "", algorithm="none", headers={"kid": service.key_id})

    answer = site.get(service.authorize(address), follow_redirects=False)

    assert_problem(answer, EXPIRED)
    assert_nobody(site)


def test_an_access_token_does_not_pass_for_an_id_token(
    site: CsrfTestClient, service: FakeSignInService
) -> None:
    service.header = {"typ": "at+jwt"}

    assert_problem(sign_in(site, service), EXPIRED)


def test_a_withdrawn_key_is_refused_and_a_new_one_is_found(
    site: CsrfTestClient, service: FakeSignInService
) -> None:
    sign_in(site, service)
    old_key = service.signing_key
    service.signing_key, service.key_id = new_key(), "key-2"
    service.published = [public_jwk(service.signing_key, "key-2")]
    service.now += 60
    browser = another_browser(site)
    assert sign_in(browser, service).status_code == 303  # the new key is looked up

    service.signing_key, service.key_id = old_key, "key-1"
    service.now += 60
    assert_problem(sign_in(another_browser(site), service, BO), EXPIRED)


def test_a_callback_nobody_asked_for_signs_nobody_in(
    site: CsrfTestClient, service: FakeSignInService
) -> None:
    """Login CSRF: the attacker's own code and state, opened in the victim's browser."""
    attackers = service.authorize(begin(another_browser(site)), BO)

    assert_problem(site.get(attackers, follow_redirects=False), EXPIRED)
    assert_signed_out(site)

    # Nor does it disturb a sign-in the victim has under way.
    own = service.authorize(begin(site))
    assert_problem(site.get(attackers, follow_redirects=False), EXPIRED)
    assert site.get(own, follow_redirects=False).headers["Location"] == "/"
    assert name_of(site) == "Ada Example"


@pytest.mark.parametrize(
    "change", [{"state": "made-up"}, {"state": ""}, {"iss": "https://evil.example.com/oidc"}]
)
def test_a_wrong_state_or_issuer_is_refused(
    site: CsrfTestClient, service: FakeSignInService, change: dict[str, str]
) -> None:
    callback = httpx2.URL(service.authorize(begin(site))).copy_merge_params(change)

    assert_problem(site.get(callback, follow_redirects=False), EXPIRED)
    assert_nobody(site)
    assert "/oidc/token" not in service.requests


def test_a_code_of_someone_else_does_not_fit_this_sign_in(
    site: CsrfTestClient, service: FakeSignInService
) -> None:
    """Code injection: the state is this browser's, the code is not. PKCE refuses it."""
    stolen = query_of(service.authorize(begin(another_browser(site)), BO))["code"]
    callback = httpx2.URL(service.authorize(begin(site))).copy_merge_params({"code": stolen})

    assert_problem(site.get(callback, follow_redirects=False), EXPIRED)
    assert_nobody(site)


def test_a_callback_works_once(site: CsrfTestClient, service: FakeSignInService) -> None:
    callback = service.authorize(begin(site))
    started = site.cookies[HOSTED_COOKIE]
    site.get(callback, follow_redirects=False)

    assert_problem(site.get(callback, follow_redirects=False), EXPIRED)
    assert name_of(site) == "Ada Example"  # still signed in

    thief = another_browser(site)  # with the cookie from before, too
    thief.cookies.set(HOSTED_COOKIE, started, domain=SITE_NAME)
    assert_problem(thief.get(callback, follow_redirects=False), EXPIRED)
    assert_signed_out(thief)


def test_a_sign_in_that_took_too_long_starts_again(
    site: CsrfTestClient, service: FakeSignInService, monkeypatch: pytest.MonkeyPatch
) -> None:
    callback = service.authorize(begin(site))
    later = time.time() + MAX_PENDING_SECONDS + 1
    monkeypatch.setattr("app.auth.sign_in.time.time", lambda: later)

    assert_problem(site.get(callback, follow_redirects=False), EXPIRED)
    assert "/oidc/token" not in service.requests  # refused here, whatever the service would say


@pytest.mark.parametrize("target", ["https://evil.example.com", "//evil.example.com", "/profile"])
def test_nobody_can_choose_where_a_sign_in_leads(
    site: CsrfTestClient, service: FakeSignInService, target: str
) -> None:
    others = {"next": target, "redirect_uri": target, "return_to": target}
    sent = site.get("/auth/login", params=others, follow_redirects=False).headers["Location"]
    assert query_of(sent)["redirect_uri"] == f"{SITE}/auth/callback"
    callback = httpx2.URL(service.authorize(sent)).copy_merge_params(others)

    assert site.get(callback, follow_redirects=False).headers["Location"] == "/"


def test_a_sign_in_from_another_of_our_names_moves_to_the_websites_address(
    site: CsrfTestClient, service: FakeSignInService
) -> None:
    answer = site.get(f"https://www.{SITE_NAME}/auth/login", follow_redirects=False)

    assert answer.headers["Location"] == f"{SITE}/auth/login?moved=1"
    assert service.requests == []


@pytest.mark.parametrize(
    "host",
    [SITE_NAME, f"{SITE_NAME}:443", f"{SITE_NAME}:8443", SITE_NAME.upper(), f"www.{SITE_NAME}"],
)
def test_no_host_header_can_keep_the_sign_in_going_round(site: CsrfTestClient, host: str) -> None:
    """The proxy may send the same `Host` whatever address the browser follows."""
    address, moves = "/auth/login", 0
    while address.startswith((SITE, "/")):
        assert moves < 2
        answer = site.get(address, headers={"Host": host}, follow_redirects=False)
        address, moves = answer.headers["Location"], moves + 1

    assert address.startswith("https://auth.example.com/oidc/auth?")
    assert moves == (2 if host.startswith("www.") else 1)


@pytest.mark.parametrize("page_first", [True, False])
def test_the_same_callback_twice_at_once_leaves_the_person_signed_in(
    site: CsrfTestClient, service: FakeSignInService, page_first: bool
) -> None:
    if page_first:
        site.session_token()
    callback = service.authorize(begin(site))
    before = site.cookies[HOSTED_COOKIE]
    late = another_browser(site)  # the same browser, whose second request left before the answer
    late.cookies.set(HOSTED_COOKIE, before, domain=SITE_NAME)
    assert site.get(callback, follow_redirects=False).status_code == 303

    answer = late.get(callback, follow_redirects=False)

    assert_problem(answer, EXPIRED)
    assert "Set-Cookie" not in answer.headers
    assert site.get("/api/v1/profile").status_code == 200


@pytest.mark.parametrize(
    "refusal",
    [{"state": "of-another"}, {"iss": "https://evil.example.com"}, {"error": "access_denied"}],
    ids=str,
)
def test_a_refused_callback_never_sets_a_cookie(
    site: CsrfTestClient, service: FakeSignInService, refusal: dict[str, str]
) -> None:
    callback = httpx2.URL(service.authorize(begin(site))).copy_merge_params(refusal)

    answer = site.get(callback, follow_redirects=False)

    assert answer.headers["Location"].startswith("/sign-in-problem/")
    assert "Set-Cookie" not in answer.headers


def test_use_another_account_works_when_the_sign_in_was_the_first_page(
    site: CsrfTestClient, service: FakeSignInService
) -> None:
    sign_in(site, service, {**ADA, "email_verified": False})

    answer = site.post(
        "/auth/logout",
        data={FIELD_NAME: site.session_token()},  # as the page about it has it
        headers={"X-CSRF-Token": ""},
        follow_redirects=False,
    )

    assert answer.headers["Location"].startswith(f"{service.issuer}/session/end?")


# --- When it does not work -------------------------------------------------------------------


@pytest.mark.parametrize("error", ["access_denied", "server_error", "<script>alert(1)</script>"])
def test_a_cancelled_sign_in_says_so(
    site: CsrfTestClient, service: FakeSignInService, error: str
) -> None:
    state = query_of(begin(site))["state"]
    answer = site.get(
        "/auth/callback",
        params={"error": error, "error_description": "raw text", "state": state},
        follow_redirects=False,
    )

    assert_problem(answer, "cancelled")


def test_a_service_that_is_down_is_a_problem_with_a_page(
    site: CsrfTestClient, service: FakeSignInService
) -> None:
    service.up = False
    assert_problem(site.get("/auth/login", follow_redirects=False), UNAVAILABLE)

    service.up, service.now = True, service.now + 60
    callback = service.authorize(begin(site))
    service.up = False
    assert_problem(site.get(callback, follow_redirects=False), UNAVAILABLE)
    assert_nobody(site)


@pytest.mark.parametrize(
    ("status", "body", "problem"),
    [
        (500, None, UNAVAILABLE),
        (401, None, UNAVAILABLE),  # our own secret is wrong
        (302, None, UNAVAILABLE),
        (400, None, EXPIRED),
        (200, b"<html>", UNAVAILABLE),
        (200, b"{}", UNAVAILABLE),
        (200, b"[" * 100_000, UNAVAILABLE),
        (200, b" " * 300_000, UNAVAILABLE),
        (200, b'{"id_token": "not a token"}', EXPIRED),
    ],
    ids=str,
)
def test_a_strange_answer_to_the_code_is_a_problem_with_a_page(
    site: CsrfTestClient,
    service: FakeSignInService,
    status: int,
    body: bytes | None,
    problem: str,
) -> None:
    service.token_status, service.token_body = status, body

    assert_problem(sign_in(site, service), problem)
    assert_nobody(site)


@pytest.mark.parametrize(
    "path", ["/auth/callback", "/auth/callback?code=a", "/auth/callback?state"]
)
def test_a_bare_callback_is_a_problem_with_a_page(site: CsrfTestClient, path: str) -> None:
    assert_problem(site.get(path, follow_redirects=False), EXPIRED)


def test_no_log_line_holds_a_code_a_token_a_secret_or_a_person(
    site: CsrfTestClient, service: FakeSignInService, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level("DEBUG")
    sign_in(site, service)
    service.id_token_claims = {"aud": "another-client"}
    callback = service.authorize(begin(site))
    code = query_of(callback)["code"]
    caplog.clear()
    site.get(callback, follow_redirects=False)

    ours = "\n".join(
        r.getMessage() for r in caplog.records if r.name.startswith(("app", "httpx.", "httpcore"))
    )
    assert "Sign-in refused" in ours
    for private in (
        code,
        "ada",
        CLIENT_SECRET,
        "test-access-token",
        in_cookie(site)["web_session"],
    ):
        assert private not in ours


# --- Hosted and local mode -------------------------------------------------------------------


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("GET", "/developers"),
        ("POST", "/developers"),
        ("PUT", "/session/developer"),
        ("DELETE", "/session/developer"),
    ],
)
def test_the_picker_does_not_exist_on_the_hosted_site(
    site: CsrfTestClient, service: FakeSignInService, method: str, path: str
) -> None:
    sign_in(site, service)

    body = {"display_name": "Eve", "email": "eve@example.com", "developer_id": 1}
    assert site.request(method, f"/api/v1{path}", json=body).status_code in (404, 405)
    assert len(rows(site, Developer)) == 1


@pytest.mark.parametrize("path", ["/auth/login", "/auth/callback"])
def test_sign_in_does_not_exist_in_local_mode(client: CsrfTestClient, path: str) -> None:
    assert client.get(path).status_code == 404
    assert client.post("/auth/logout").status_code == 404


def test_the_cookie_of_a_local_picker_opens_nothing_on_the_hosted_site(
    site: CsrfTestClient, service: FakeSignInService, settings: Settings
) -> None:
    """Even signed with the site's own secret: the site never reads a developer's ID."""
    sign_in(site, service)
    (developer,) = rows(site, Developer)
    secret = hosted_settings("sqlite://").session_secret
    assert secret is not None
    said = json.dumps({"developer_id": developer.id}).encode()
    forged = TimestampSigner(secret.get_secret_value()).sign(b64encode(said)).decode()
    thief = another_browser(site)
    thief.cookies.set(HOSTED_COOKIE, forged, domain=SITE_NAME)

    assert_signed_out(thief)


# --- A request with an Authorization header --------------------------------------------------


@pytest.mark.parametrize("sent", ["Bearer test-token", "Basic dGVzdA==", ""])
def test_an_authorization_header_is_never_helped_by_the_cookie(
    site: CsrfTestClient, service: FakeSignInService, sent: str
) -> None:
    sign_in(site, service)
    headers = {"Authorization": sent}

    read = site.get("/api/v1/profile", headers=headers)
    site.send_token = False
    write = site.post("/api/v1/profile/custom-skills", headers=headers, json={"name": "Zig"})
    file = site.get("/account/export", headers=headers, follow_redirects=False)
    form = site.post("/auth/logout", headers=headers, follow_redirects=False)

    assert read.status_code == write.status_code == 401
    assert read.json()["type"] == "urn:waystack:problem:not-signed-in"
    assert file.headers["Location"] == "/"
    assert_problem(form, "sign-out-refused")  # outside the API, the CSRF check stays
    assert site.get("/api/v1/profile").status_code == 200  # the cookie's session is untouched


# --- Where the website takes over -------------------------------------------------------------


def test_the_website_has_the_words_for_every_problem() -> None:
    page = PROJECT_ROOT / "frontend/src/pages/account/SignInProblem.tsx"
    problems = page.read_text().partition("PROBLEMS")[2].partition("\n};")[0]

    assert set(re.findall(r'^  "?([a-z-]+)"?: \{', problems, re.M)) == {*Problem}


def test_a_new_proof_leads_to_the_deletion(
    site: CsrfTestClient, service: FakeSignInService
) -> None:
    proved = sign_in(site, service, prove=True)

    assert proved.headers["Location"] == "/account#delete"
    assert in_cookie(site).keys() == {"web_session"}


def test_someone_whose_account_was_deleted_is_told_so(
    site: CsrfTestClient, service: FakeSignInService
) -> None:
    sign_in(site, service, prove=True)
    service.api_status = 500
    site.post("/api/v1/account/deletion", json={"confirmation": "delete everything"})

    assert_problem(sign_in(site, service), "account-deleted")


@pytest.mark.parametrize("path", ["/auth/logout", "/account/sign-out-everywhere"])
def test_the_service_sends_everyone_back_to_the_start_page(
    site: CsrfTestClient, service: FakeSignInService, path: str
) -> None:
    sign_in(site, service)

    left = site.post(path, follow_redirects=False).headers["Location"]

    assert query_of(left)["post_logout_redirect_uri"] == f"{SITE}/"
    assert_nobody_signed_in(site)


@pytest.mark.parametrize("path", ["/auth/logout", "/account/sign-out-everywhere"])
def test_a_sign_out_while_the_service_is_down_says_who_may_still_be_signed_in(
    site: CsrfTestClient, service: FakeSignInService, path: str
) -> None:
    sign_in(site, service)
    service.up, service.now = False, service.now + 3600

    assert_problem(site.post(path, follow_redirects=False), "still-signed-in-there")
    assert rows(site, WebSession) == []


def test_moving_to_the_websites_address_keeps_that_a_proof_is_asked(site: CsrfTestClient) -> None:
    link = f"https://www.{SITE_NAME}/auth/login?prove=1"

    moved = site.get(link, follow_redirects=False).headers["Location"]

    assert moved == f"{SITE}/auth/login?moved=1&prove=1"


# --- Signing out from a page that is older than the session -----------------------------------


SIGN_OUTS = {
    "/auth/logout": "sign-out-refused",
    "/account/sign-out-everywhere": "sign-out-everywhere-refused",
}


@pytest.mark.parametrize(("path", "name"), SIGN_OUTS.items())
@pytest.mark.parametrize("token", [None, "an-older-token"])
def test_a_sign_out_with_an_old_token_says_so_and_can_be_tried_again(
    site: CsrfTestClient, service: FakeSignInService, path: str, name: str, token: str | None
) -> None:
    sign_in(site, service)
    site.session_token()  # a page, whose token is of this session
    cookie = in_cookie(site)
    site.send_token = False

    refused = site.post(path, data={FIELD_NAME: token} if token else {}, follow_redirects=False)

    assert_problem(refused, name)
    assert len(rows(site, WebSession)) == 1  # the check is as strict as ever
    assert "set-cookie" not in refused.headers
    assert in_cookie(site) == cookie
    left = site.post(path, data={FIELD_NAME: site.session_token()}, follow_redirects=False)
    assert left.headers["Location"].startswith(f"{service.issuer}/session/end?")
    assert rows(site, WebSession) == []


@pytest.mark.parametrize(("path", "name"), SIGN_OUTS.items())
def test_a_forged_sign_out_from_another_site_changes_no_cookie(
    site: CsrfTestClient, service: FakeSignInService, path: str, name: str
) -> None:
    """The browser sends no cookie with it. A cookie in the answer would replace the one of the
    session, and so sign the person out after all."""
    sign_in(site, service)
    stranger = another_browser(site)
    stranger.send_token = False

    refused = stranger.post(path, follow_redirects=False)

    assert_problem(refused, name)
    assert "set-cookie" not in refused.headers
    assert len(rows(site, WebSession)) == 1
