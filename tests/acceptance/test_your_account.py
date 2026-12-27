"""The "Your account" page and its JSON API (#262): download everything, delete it for good.
The hosted site's sign-in service is invented (`tests/hosted.py`)."""

import asyncio
import re
import threading
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from typing import Any, cast

import pytest
from fastapi import FastAPI
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm.exc import StaleDataError
from sqlmodel import Session, select

import app.budget_warnings
from app.account_deletion import SignInRemovals, delete_developer
from app.budget_warnings import claim_warnings
from app.config import Settings
from app.csrf import HEADER_NAME
from app.domain.budget import DECIDED, SiteWarning
from app.llm.paid_calls import PaidCall, metered
from app.main import create_app
from app.models import Account, AccountDeletion, Developer, WebSession
from app.web import DbSession, SessionDeveloper, get_now
from tests.acceptance.test_cap_profile import create_developer
from tests.conftest import CsrfTestClient
from tests.databases import stored_rows
from tests.hosted import (
    ADA,
    FakeSignInService,
    begin,
    hosted_app,
    hosted_browser,
    query_of,
    sign_in,
)

TEMPORARY_DOMAIN = "mailinator.com"  # on the list of app/data
TEMPORARY = {**ADA, "email": f"ada@{TEMPORARY_DOMAIN}"}
UNVERIFIED = {**ADA, "email_verified": False}
BO = {**ADA, "sub": "bo", "name": "Bo Example", "email": "bo@example.com"}
CONFIRMED = {"confirmation": "delete everything"}
API = "/api/v1/account"


@pytest.fixture
def service() -> FakeSignInService:
    return FakeSignInService()


@pytest.fixture
def site(database_url: str, service: FakeSignInService) -> Iterator[CsrfTestClient]:
    with hosted_browser(hosted_app(database_url, service)) as browser:
        yield browser


@pytest.fixture
def local(settings: Settings) -> Iterator[CsrfTestClient]:
    with CsrfTestClient(create_app(settings)) as client:
        yield client


def app_of(client: CsrfTestClient) -> FastAPI:
    return cast(FastAPI, client.app)


def another_browser(site: CsrfTestClient) -> CsrfTestClient:
    browser = hosted_browser(app_of(site))
    browser.portal = site.portal
    return browser


def rows[T](client: CsrfTestClient, table: type[T]) -> list[T]:
    with Session(app_of(client).state.engine) as session:
        return list(session.exec(select(table)).all())


def later(client: CsrfTestClient, wait: timedelta) -> None:
    app_of(client).dependency_overrides[get_now] = lambda: datetime.now(UTC) + wait


def assert_signed_out(client: CsrfTestClient) -> None:
    assert client.get("/account", follow_redirects=False).headers["Location"] == "/"
    for path in ("/api/v1/profile", f"{API}/export"):
        assert client.get(path).status_code == 401


# --- What the website's page shows (#301) ----------------------------------------------------


def test_the_api_says_what_your_account_shows(
    site: CsrfTestClient, service: FakeSignInService
) -> None:
    app_of(site).dependency_overrides[get_now] = lambda: datetime(2030, 1, 31, 23, tzinfo=UTC)
    sign_in(site, service)

    shown = site.get(API)

    assert shown.headers["Cache-Control"] == "no-store"
    account = shown.json()
    allowance = account.pop("ai_allowance")
    assert allowance == site.get("/api/v1/profile/ai-allowance").json()["periods"]
    assert [use["period"] for use in allowance] == ["month", "day"]
    assert account == {
        "display_name": "Ada Example",
        "email": "ada@example.com",
        "since": "2030-01-31",
        "email_refusal": None,
        "usage_kept_until": "2030-01-31",
        "deletion": {
            "confirmation": "delete everything",
            "new_sign_in_needed": True,
            "minutes_after_sign_in": 10,
        },
    }


def test_the_api_says_when_a_new_sign_in_is_needed(
    site: CsrfTestClient, service: FakeSignInService
) -> None:
    sign_in(site, service, prove=True)
    assert site.get(API).json()["deletion"]["new_sign_in_needed"] is False

    later(site, timedelta(minutes=11))

    assert site.get(API).json()["deletion"]["new_sign_in_needed"] is True


@pytest.mark.parametrize(
    ("now", "refusal"), [(TEMPORARY, "temporary"), (UNVERIFIED, "not verified")]
)
def test_the_api_says_why_only_the_account_opens(
    site: CsrfTestClient, service: FakeSignInService, now: dict[str, Any], refusal: str
) -> None:
    sign_in(site, service)
    sign_in(site, service, now)

    account = site.get(API).json()

    assert account["email_refusal"] == refusal
    assert account["email"] == "ada@example.com"  # the one Waystack knows, not the refused one


def test_a_local_profile_has_no_sign_in_to_show(local: CsrfTestClient) -> None:
    assert local.get(API).status_code == 401
    create_developer(local)

    account = local.get(API).json()

    assert account["since"] is account["email_refusal"] is account["usage_kept_until"] is None
    assert account["deletion"]["new_sign_in_needed"] is False
    assert account["email"].endswith("@example.com")


# --- Download --------------------------------------------------------------------------------


def test_the_header_leads_to_the_page_and_the_page_to_the_file(
    site: CsrfTestClient, service: FakeSignInService
) -> None:
    sign_in(site, service)

    assert 'href="/account"' in site.get("/profile").text
    page = site.get("/account")
    assert page.headers["Cache-Control"] == "no-store"
    assert "ada@example.com" in page.text
    assert page.text.index('href="/account/export"') < page.text.index('id="delete"')
    assert "your connected assistants, and your AI use" in page.text

    file = site.get("/account/export")
    assert file.headers["Content-Type"] == "application/json"
    assert file.headers["Cache-Control"] == "no-store"
    assert re.fullmatch(
        r'attachment; filename="waystack-export-\d{4}-\d\d-\d\d\.json"',
        file.headers["Content-Disposition"],
    )
    data = file.json()
    assert data["developer"]["display_name"] == "Ada Example"
    assert data["account"]["subject"] == "ada"
    assert data["exported_at"].endswith("Z")

    same = site.get(f"{API}/export")
    assert same.headers["Cache-Control"] == "no-store"
    assert same.json() | {"exported_at": 0} == data | {"exported_at": 0}


def test_the_file_holds_no_session_value_or_hash(
    site: CsrfTestClient, service: FakeSignInService
) -> None:
    sign_in(site, service)
    (stored,) = rows(site, WebSession)

    file = site.get("/account/export")

    assert stored.token_hash not in file.text
    (session,) = file.json()["account"]["sessions"]
    assert session.keys() == {"created_at", "last_used_at", "expires_at"}


def test_a_download_changes_nothing(local: CsrfTestClient) -> None:
    create_developer(local)
    local.post("/roadmaps", data={"template_id": "python-backend"})
    before = stored_rows(app_of(local).state.engine)

    local.get("/account/export")

    assert stored_rows(app_of(local).state.engine) == before


# --- Deletion on the hosted site -------------------------------------------------------------


def test_an_account_is_deleted_here_and_at_the_sign_in_service(
    site: CsrfTestClient, service: FakeSignInService
) -> None:
    phone = another_browser(site)
    sign_in(phone, service)
    sign_in(site, service, prove=True)

    gone = site.post("/account/deletion", data=CONFIRMED)

    assert gone.status_code == 200
    assert "so is your account at the sign-in service" in gone.text
    assert service.users == set()
    assert rows(site, Developer) == rows(site, Account) == rows(site, WebSession) == []
    assert_signed_out(site)
    assert_signed_out(phone)

    sign_in(site, service, {**ADA, "sub": "ada-again"})  # a new sign-up with the same email
    assert site.get("/profile").status_code == 200


def test_the_api_deletes_too(site: CsrfTestClient, service: FakeSignInService) -> None:
    sign_in(site, service, prove=True)

    gone = site.post(f"{API}/deletion", json=CONFIRMED)

    assert (gone.status_code, gone.json()) == (200, {"sign_in_account": "deleted"})
    assert service.users == set()
    assert_signed_out(site)


@pytest.mark.parametrize("typed", ["", "delete", "yes"])
def test_nothing_is_deleted_without_the_typed_words(
    site: CsrfTestClient, service: FakeSignInService, typed: str
) -> None:
    sign_in(site, service, prove=True)

    page = site.post("/account/deletion", data={"confirmation": typed})
    answer = site.post(f"{API}/deletion", json={"confirmation": typed})

    assert (page.status_code, answer.status_code) == (422, 422)
    assert "Nothing was deleted" in page.text
    assert rows(site, Account)
    assert site.post("/account/deletion", data={"confirmation": " Delete  EVERYTHING "}).is_success


def test_a_deletion_needs_a_new_proof_of_who_it_is(
    site: CsrfTestClient, service: FakeSignInService
) -> None:
    sign_in(site, service)
    page = site.get("/account").text
    assert 'action="/account/deletion"' not in page
    assert 'href="/auth/login?prove=1"' in page
    assert site.post("/account/deletion", data=CONFIRMED).status_code == 403
    refused = site.post(f"{API}/deletion", json=CONFIRMED)
    assert refused.status_code == 403
    assert refused.json()["type"].endswith("recent-sign-in-needed")

    asked = query_of(begin(site, prove=True))
    assert (asked["prompt"], "max_age" in asked) == ("login", True)
    back = sign_in(site, service, prove=True)
    assert back.headers["Location"] == "/account#delete"
    assert 'action="/account/deletion"' in site.get("/account").text

    later(site, timedelta(minutes=11))
    assert site.post("/account/deletion", data=CONFIRMED).status_code == 403
    assert rows(site, Account)


def test_a_service_that_did_not_ask_again_proves_nothing(
    site: CsrfTestClient, service: FakeSignInService
) -> None:
    """Whoever takes `prompt=login` out of the address gets no proof for it."""
    sign_in(site, service)
    service.asked_again = False

    assert sign_in(site, service, prove=True).status_code == 400
    long_ago = {**ADA, "auth_time": int(datetime.now(UTC).timestamp()) - 3600}
    assert sign_in(site, service, long_ago, prove=True).status_code == 400

    assert site.post("/account/deletion", data=CONFIRMED).status_code == 403


def test_while_the_service_is_down_the_person_is_told_and_refused(
    site: CsrfTestClient, service: FakeSignInService
) -> None:
    sign_in(site, service, prove=True)
    service.api_status = 500

    gone = site.post("/account/deletion", data=CONFIRMED)

    assert "still being removed" in gone.text
    assert rows(site, Developer) == []
    (record,) = rows(site, AccountDeletion)
    assert (record.attempts, record.last_error) == (1, "SignInServiceUnavailable")

    refused = sign_in(site, service)
    assert refused.status_code == 403
    assert "This account was deleted" in refused.text
    assert rows(site, Developer) == []
    assert_signed_out(site)

    service.api_status = None
    trying: SignInRemovals = app_of(site).state.sign_in_removals
    assert site.portal
    assert site.portal.call(trying.attempt, record.issuer, record.subject)
    assert service.users == set()


def test_the_api_says_that_the_removal_goes_on(
    site: CsrfTestClient, service: FakeSignInService
) -> None:
    sign_in(site, service, prove=True)
    service.api_status = 503

    gone = site.post(f"{API}/deletion", json=CONFIRMED)

    assert gone.json() == {"sign_in_account": "being deleted"}


def test_the_data_is_gone_before_the_service_is_asked(
    site: CsrfTestClient, service: FakeSignInService
) -> None:
    sign_in(site, service, prove=True)
    left: list[int] = []
    service.while_deleting = lambda: left.append(len(rows(site, Developer)))

    site.post("/account/deletion", data=CONFIRMED)

    assert left == [0]


def test_other_sites_cannot_delete(site: CsrfTestClient, service: FakeSignInService) -> None:
    sign_in(site, service, prove=True)

    for path, body in (
        ("/account/deletion", {"data": CONFIRMED}),
        (f"{API}/deletion", {"json": CONFIRMED}),
    ):
        options: dict[str, Any] = body
        refused = site.post(path, headers={HEADER_NAME: "wrong"}, **options)
        assert refused.status_code == 403
        token = {"Authorization": "Bearer test"}
        assert not site.post(path, headers=token, follow_redirects=False, **options).is_success
    assert rows(site, Account)


def test_the_page_says_before_the_deletion_what_is_kept(
    site: CsrfTestClient, service: FakeSignInService
) -> None:
    app_of(site).dependency_overrides[get_now] = lambda: datetime(2030, 1, 31, 23, tzinfo=UTC)
    sign_in(site, service)

    page = site.get("/account").text

    assert "evidence, the list of your connected assistants, and your account at" in page
    for outside in ("AI providers", "Tavily", "outside our server"):
        assert outside in page
    assert "up to ten weeks, backups included" in page
    kept = page.index("coded fingerprint of each email address you used it with")
    assert "until the end of January 2030 (UTC)" in page[kept:]
    assert "backups can hold it for up to 30 days more" in page[kept:]
    assert "anonymous" not in page
    assert kept < page.index("Sign in again to delete")


@pytest.mark.parametrize("path", ["/account/deletion", f"{API}/deletion"])
def test_an_unusable_token_is_tried_again_and_no_server_error(
    site: CsrfTestClient, service: FakeSignInService, path: str
) -> None:
    sign_in(site, service, prove=True)
    service.token_body = '{"access_token": "t\u00f6ken"}'.encode()

    body: dict[str, Any] = {"json" if path.startswith("/api") else "data": CONFIRMED}
    gone = site.post(path, **body)

    assert gone.status_code == 200
    assert "being removed" in gone.text or "being deleted" in gone.text
    assert rows(site, Developer) == []
    assert len(rows(site, AccountDeletion)) == 1


@pytest.mark.parametrize("path", ["/account/deletion", f"{API}/deletion"])
def test_an_unexpected_error_at_the_service_is_no_server_error(
    site: CsrfTestClient,
    service: FakeSignInService,
    path: str,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """The data is gone already: whatever happens next, they are told so."""
    sign_in(site, service, prove=True)

    def break_down() -> None:
        raise RuntimeError("ada@example.com")

    service.while_deleting = break_down

    body: dict[str, Any] = {"json" if path.startswith("/api") else "data": CONFIRMED}
    gone = site.post(path, **body)

    assert gone.status_code == 200
    assert "being removed" in gone.text or "being deleted" in gone.text
    assert rows(site, Developer) == []
    assert len(rows(site, AccountDeletion)) == 1
    assert "RuntimeError" in caplog.text
    assert "ada@example.com" not in caplog.text


# --- A database error is "deleted meanwhile" only when somebody was --------------------------


@pytest.mark.parametrize("error", [IntegrityError("x", {}, Exception()), StaleDataError("x")])
@pytest.mark.parametrize("signed_in", [True, False])
def test_a_real_error_stays_one(settings: Settings, error: Exception, signed_in: bool) -> None:
    app = create_app(settings)

    def fail(_: SessionDeveloper) -> None:
        raise error

    app.add_api_route("/test-error", fail)
    with CsrfTestClient(app) as client:
        client._transport.raise_server_exceptions = False  # pyright: ignore
        if signed_in:
            create_developer(client)
        assert client.get("/test-error", follow_redirects=False).status_code == 500


def test_a_request_that_began_with_a_deleted_developer_is_signed_out(settings: Settings) -> None:
    app = create_app(settings)

    def fail(developer: SessionDeveloper, session: DbSession) -> None:
        assert developer and developer.id
        delete_developer(session, developer.id, None, now=datetime.now(UTC))
        raise StaleDataError("x")

    app.add_api_route("/test-error", fail)
    with CsrfTestClient(app) as client:
        create_developer(client)
        answer = client.get("/test-error", follow_redirects=False)
    assert (answer.status_code, answer.headers["Location"]) == (303, "/")


# --- Someone whose email is refused today ----------------------------------------------------


@pytest.mark.parametrize("now", [TEMPORARY, UNVERIFIED])
def test_a_refused_email_still_opens_the_download_and_the_deletion_only(
    site: CsrfTestClient, service: FakeSignInService, now: dict[str, Any]
) -> None:
    sign_in(site, service)
    sign_in(site, service, now, prove=True)

    assert site.get("/").url.path == "/account"
    assert site.get("/profile").url.path == "/account"  # not signed out by a wrong turn
    for path in ("/api/v1/profile", "/api/v1/profile/ai-allowance"):
        assert site.get(path).status_code == 401
    page = site.get("/account").text
    assert "only this page opens" in page
    assert 'action="/auth/logout"' in page
    assert 'href="/profile"' not in page
    assert site.get("/account/export").json()["account"]["email"] == "ada@example.com"
    assert site.get(f"{API}/export").status_code == 200

    assert site.post("/account/deletion", data=CONFIRMED).status_code == 200
    assert rows(site, Developer) == []


def test_a_new_person_with_a_refused_email_gets_no_account(
    site: CsrfTestClient, service: FakeSignInService
) -> None:
    for claims in (TEMPORARY, UNVERIFIED):
        assert sign_in(site, service, claims).status_code == 403
    assert rows(site, Developer) == []


def test_an_accepted_email_opens_everything_again(
    site: CsrfTestClient, service: FakeSignInService
) -> None:
    sign_in(site, service)
    sign_in(site, service, TEMPORARY)
    sign_in(site, service)

    assert site.get("/profile").url.path == "/profile"


# --- Stopping the app ------------------------------------------------------------------------


def test_the_app_stops_with_both_background_tasks_at_work(
    database_url: str,
    service: FakeSignInService,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A removal and a look for a budget warning are under way: the look ends, nothing is left."""
    removing, looking, go_on = threading.Event(), threading.Event(), threading.Event()

    async def remove(_: SignInRemovals) -> None:
        removing.set()
        await asyncio.Event().wait()

    def look(*args: Any) -> list[SiteWarning]:
        looking.set()
        assert go_on.wait(5)
        return claim_warnings(*args)

    monkeypatch.setattr(SignInRemovals, "attempt_due", remove)
    monkeypatch.setattr(app.budget_warnings, "claim_warnings", look)
    hosted = hosted_app(database_url, service)

    async def run() -> None:
        async with hosted.router.lifespan_context(hosted):
            most = DECIDED.site_day
            assert most is not None
            async with metered(
                hosted.state.chat_models.meter, PaidCall("review", "test", "model", most)
            ) as made:
                made.cost = most
            assert await asyncio.to_thread(removing.wait, 5)
            assert await asyncio.to_thread(looking.wait, 5)
            asyncio.get_running_loop().call_later(0.1, go_on.set)
        assert asyncio.all_tasks() == {asyncio.current_task()}

    asyncio.run(run())
    assert "AI budget for the day is reached" in caplog.text
    assert "warnings failed" not in caplog.text


# --- Local mode ------------------------------------------------------------------------------


def test_a_local_profile_is_deleted_after_the_typed_words(local: CsrfTestClient) -> None:
    create_developer(local)
    page = local.get("/account").text
    assert "Delete this profile" in page
    assert "sign-in service" not in page
    assert "fingerprint" not in page
    assert "assistants" not in page
    assert "paths and evidence." in page
    assert local.post("/account/deletion", data={"confirmation": "no"}).status_code == 422

    gone = local.post("/account/deletion", data=CONFIRMED)

    assert "Your data is deleted" in gone.text
    assert rows(local, Developer) == rows(local, AccountDeletion) == []
    assert local.get("/profile", follow_redirects=False).headers["Location"] == "/"

    create_developer(local)
    assert local.post(f"{API}/deletion", json=CONFIRMED).json() == {"sign_in_account": "none"}
    assert rows(local, Developer) == []


# --- Sign out everywhere (#306) --------------------------------------------------------------


@pytest.mark.parametrize("way", ["page", "api"])
def test_signing_out_everywhere_ends_every_session_of_theirs_and_no_one_elses(
    site: CsrfTestClient, service: FakeSignInService, way: str
) -> None:
    phone, bo = another_browser(site), another_browser(site)
    sign_in(phone, service)
    sign_in(bo, service, BO)
    sign_in(site, service)
    assert 'action="/account/sign-out-everywhere"' in site.get("/account").text

    if way == "page":
        left = site.post("/account/sign-out-everywhere", follow_redirects=False)
        assert left.status_code == 303
        address = left.headers["Location"]
    else:
        left = site.delete(f"{API}/sessions")
        assert left.status_code == 200
        address = left.json()["sign_out_address"]

    assert address.startswith(f"{service.issuer}/session/end?")
    assert query_of(address)["post_logout_redirect_uri"] == f"{service.site}/"
    assert_signed_out(site)
    assert_signed_out(phone)
    assert bo.get("/profile", follow_redirects=False).status_code == 200
    assert len(rows(site, WebSession)) == 1
    assert len(rows(site, Account)) == 2  # nothing else is gone

    sign_in(phone, service)
    assert phone.get("/profile", follow_redirects=False).status_code == 200


def test_signing_out_everywhere_works_while_the_service_is_down(
    site: CsrfTestClient, service: FakeSignInService
) -> None:
    phone = another_browser(site)
    for way in ("page", "api"):
        service.up = True
        sign_in(phone, service)
        sign_in(site, service)
        service.up, service.now = False, service.now + 3600
        if way == "page":
            page = site.post("/account/sign-out-everywhere")
            assert "You are signed out of Waystack" in page.text
        else:
            assert site.delete(f"{API}/sessions").json() == {"sign_out_address": None}
        assert_signed_out(site)
        assert_signed_out(phone)
        service.now += 3600  # past the pause after a failed download


def test_a_session_that_only_opens_this_page_can_sign_out_everywhere(
    site: CsrfTestClient, service: FakeSignInService
) -> None:
    phone = another_browser(site)
    sign_in(phone, service)
    sign_in(site, service, TEMPORARY)

    site.post("/account/sign-out-everywhere", follow_redirects=False)

    assert rows(site, WebSession) == []


def test_other_sites_cannot_sign_anyone_out(
    site: CsrfTestClient, service: FakeSignInService
) -> None:
    sign_in(site, service)

    for method, path in (("POST", "/account/sign-out-everywhere"), ("DELETE", f"{API}/sessions")):
        assert site.request(method, path, headers={HEADER_NAME: "wrong"}).status_code == 403
        bearer = {"Authorization": "Bearer test"}
        answer = site.request(method, path, headers=bearer, follow_redirects=False)
        assert not answer.is_success
    assert len(rows(site, WebSession)) == 1


def test_nobody_signs_out_everywhere_in_local_mode(local: CsrfTestClient) -> None:
    create_developer(local)

    assert "Sign out everywhere" not in local.get("/account").text
    assert local.post("/account/sign-out-everywhere").status_code == 404
    refused = local.delete(f"{API}/sessions")
    assert refused.status_code == 404
    assert refused.json()["type"] == "urn:waystack:problem:not-found"
    assert local.get("/api/v1/profile").status_code == 200
