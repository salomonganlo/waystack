"""The assistants a developer connected (#303): the list, and "Remove access". The website and the
MCP process are the real apps on one database; the sign-in service is invented."""

import logging
import re
import time
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, cast

import httpx2
import pytest
from fastapi import FastAPI
from sqlalchemy import Engine, event, text
from sqlmodel import Session, select
from starlette.testclient import TestClient

from app.config import PROJECT_ROOT
from app.csrf import HEADER_NAME
from app.models import AssistantApproval
from tests.acceptance.test_cap_profile import create_developer
from tests.acceptance.test_mcp_hosted import MCP_SITE, MCP_URL, mcp_app
from tests.conftest import CsrfTestClient
from tests.hosted import (
    ADA,
    FakeSignInService,
    hosted_app,
    hosted_browser,
    sign_in,
)
from tests.unit.test_tokens import sign

API = "/api/v1/account"
CLIENT = "https://assistant.example.com/oauth/client.json"
REFRESHED = "authorization_code refresh_token"
OTHER_CLIENT = "https://helper.example.org/client"
BO = {**ADA, "sub": "bo", "name": "Bo Example", "email": "bo@example.com"}
LIST_TOOLS = {"jsonrpc": "2.0", "id": 1, "method": "tools/list"}
READ_PROFILE = {
    "jsonrpc": "2.0",
    "id": 1,
    "method": "tools/call",
    "params": {"name": "get_skill_profile", "arguments": {}},
}


@dataclass
class World:
    service: FakeSignInService
    ada: CsrfTestClient
    bo: CsrfTestClient
    assistant: TestClient
    approvals: int = 0

    def approve(self, subject: str = "ada", client: str = CLIENT) -> dict[str, Any]:
        """The developer lets an assistant in, at the sign-in service: what its tokens say."""
        self.approvals += 1
        return {
            "sub": subject,
            "client_id": client,
            "waystack_grant": f"grant-{self.approvals}",
            "waystack_grant_type": "authorization_code",
        }

    def token(self, approval: dict[str, Any], *, age: int = 0, **changes: Any) -> str:
        """A token of the approval, made `age` seconds ago."""
        now = int(time.time())
        claims = {"aud": MCP_URL, "iat": now - age, **approval, **changes}
        return sign(self.service.signing_key, **claims)

    def call(self, token: str, body: Any = READ_PROFILE) -> httpx2.Response:
        return self.assistant.post(
            "/mcp",
            json=body,
            headers={
                "Authorization": f"Bearer {token}",
                "Accept": "application/json, text/event-stream",
            },
        )

    def use(self, approval: dict[str, Any]) -> None:
        answer = self.call(self.token(approval))
        assert answer.status_code == 200, answer.text
        assert answer.json()["result"]["isError"] is False

    def is_refused(self, approval: dict[str, Any], **token: Any) -> bool:
        answer = self.call(self.token(approval, **token))
        if answer.status_code == 200:
            return False
        assert answer.status_code == 401
        assert 'error="invalid_token"' in answer.headers["WWW-Authenticate"]
        return True

    @property
    def engine(self) -> Any:
        return cast(FastAPI, self.ada.app).state.engine

    def move_back(self, by: timedelta) -> None:
        """Everything so far happened `by` earlier."""
        with Session(self.engine) as session:
            for row in session.exec(select(AssistantApproval)):
                row.first_used_at -= by
                row.last_used_at -= by
                if row.removed_at is not None:
                    row.removed_at -= by
                session.add(row)
            session.commit()


@pytest.fixture
def world(database_url: str) -> Iterator[World]:
    service = FakeSignInService()
    app = hosted_app(database_url, service)
    with hosted_browser(app) as ada:
        bo = hosted_browser(app)
        bo.portal = ada.portal
        sign_in(ada, service)
        sign_in(bo, service, BO)
        with TestClient(
            mcp_app(database_url, service.answer_the_app), base_url=MCP_SITE
        ) as assistant:
            yield World(service, ada, bo, assistant)


def listed(browser: CsrfTestClient) -> list[dict[str, Any]]:
    answer = browser.get(f"{API}/assistants")
    assert answer.status_code == 200, answer.text
    return answer.json()


def remove(browser: CsrfTestClient, assistant_id: int) -> int:
    return browser.delete(f"{API}/assistants/{assistant_id}").status_code


def remove_only(browser: CsrfTestClient) -> None:
    (assistant,) = listed(browser)
    assert remove(browser, assistant["id"]) == 204


# --- The list ----------------------------------------------------------------------------------


def test_an_assistant_is_listed_from_its_first_call(world: World) -> None:
    assert listed(world.ada) == []
    before = datetime.now(UTC)

    world.use(world.approve())

    (assistant,) = listed(world.ada)
    assert assistant["name"] == "assistant.example.com"
    assert assistant["client_id"] == CLIENT
    assert assistant["first_used_at"] == assistant["last_used_at"]
    used = datetime.fromisoformat(assistant["first_used_at"])
    assert before <= used <= datetime.now(UTC)
    assert listed(world.bo) == []


def test_approvals_of_one_assistant_are_one_line(world: World) -> None:
    world.use(world.approve())
    world.move_back(timedelta(days=3))
    world.use(world.approve(client=OTHER_CLIENT))
    world.move_back(timedelta(days=1))
    world.use(world.approve())  # on another device, say

    newest, other = listed(world.ada)

    assert (newest["name"], other["name"]) == ("assistant.example.com", "helper.example.org")
    first, last = (datetime.fromisoformat(newest[at]) for at in ("first_used_at", "last_used_at"))
    assert timedelta(days=3, hours=23) < last - first < timedelta(days=4, hours=1)


@pytest.mark.parametrize(
    ("client", "name"),
    [
        ("https://assistant.example.com@example.com/client", "example.com"),
        ("https://\u0430ssistant.example.com/client", "xn--ssistant-06g.example.com"),
        ("a1b2c3registered", "a1b2c3registered"),
        ("https://a:b/client", "Unknown assistant"),
        ("https://known.example.com\u2044x.example.com/c", "Unknown assistant"),
        ("https://\U0001f512.kn\u043ewn.example.com/c", "Unknown assistant"),
        ("https://known.example.com\\.other.example.com/c", "Unknown assistant"),
        ("https://other.example.com\\@known.example.com/c", "Unknown assistant"),
        ("https://known.example.com%2Fx.example.com/c", "Unknown assistant"),
        ("kn\u043ewn", "Unknown assistant"),
        ("mailto:known.example.com", "Unknown assistant"),
        (f"https://known.example.com.{'x' * 300}.example.org/c", f"...{'x' * 85}.example.org"),
    ],
    ids=[
        "user name in front",
        "look-alike letter",
        "registered by hand",
        "no address",
        "look-alike slash",
        "a sign no address has",
        "backslash",
        "backslash before a user name",
        "encoded slash",
        "look-alike letter without a site",
        "no site",
        "very long: its end says whose it is",
    ],
)
def test_the_name_is_the_site_that_describes_the_assistant(
    world: World, client: str, name: str
) -> None:
    world.use(world.approve(client=client))

    (assistant,) = listed(world.ada)
    assert (assistant["name"], assistant["client_id"]) == (name, client)
    (exported,) = world.ada.get(f"{API}/export").json()["connected_assistants"]
    assert (exported["name"], exported["client_id"]) == (name, client)


def test_the_last_use_is_written_at_most_once_an_hour(world: World) -> None:
    approval = world.approve()
    world.use(approval)
    (first,) = listed(world.ada)
    writes: list[str] = []

    def note(_conn: Any, _cursor: Any, statement: str, *_: Any) -> None:
        if statement.startswith(("INSERT", "UPDATE", "DELETE")):
            writes.append(statement)

    def writes_of_three_calls() -> int:
        writes.clear()
        event.listen(Engine, "before_cursor_execute", note)  # the MCP process has its own engine
        try:
            for _ in range(3):
                assert world.call(world.token(approval), LIST_TOOLS).status_code == 200
        finally:
            event.remove(Engine, "before_cursor_execute", note)
        return len(writes)

    assert writes_of_three_calls() == 0
    assert listed(world.ada) == [first]

    world.move_back(timedelta(hours=2))
    assert writes_of_three_calls() == 1

    (later,) = listed(world.ada)
    assert later["last_used_at"] >= first["last_used_at"]
    assert later["first_used_at"] < first["first_used_at"]


# --- Remove access -----------------------------------------------------------------------------


def test_a_removed_assistant_is_refused_on_its_next_call(world: World) -> None:
    approval, other = world.approve(), world.approve(client=OTHER_CLIENT)
    of_bo = world.approve("bo")
    for each in (approval, other, of_bo):
        world.use(each)
    token = world.token(approval)
    (shown,) = (a for a in listed(world.ada) if a["client_id"] == CLIENT)

    assert remove(world.ada, shown["id"]) == 204

    for body in (READ_PROFILE, LIST_TOOLS):
        answer = world.call(token, body)
        assert answer.status_code == 401
        assert 'error="invalid_token"' in answer.headers["WWW-Authenticate"]
        assert "Ada" not in answer.text
    assert [a["client_id"] for a in listed(world.ada)] == [OTHER_CLIENT]
    world.use(other)
    world.use(of_bo)  # the same assistant, connected by someone else
    assert len(listed(world.bo)) == 1


def test_a_removal_does_not_need_the_sign_in_service(world: World) -> None:
    approval = world.approve()
    world.use(approval)
    world.service.up = False

    remove_only(world.ada)

    assert world.is_refused(approval)
    assert listed(world.ada) == []


def test_only_a_new_approval_lets_a_removed_assistant_in_again(world: World) -> None:
    old = world.approve()
    world.use(old)
    remove_only(world.ada)
    world.move_back(timedelta(minutes=5))
    assert world.is_refused(old)  # a token refreshed after the removal

    new = world.approve()
    world.use(new)

    (assistant,) = listed(world.ada)
    assert assistant["client_id"] == CLIENT
    assert world.is_refused(old)
    remove_only(world.ada)
    assert world.is_refused(new)


def test_a_removal_ends_every_approval_of_the_assistant(world: World) -> None:
    approvals = [world.approve(), world.approve()]
    for approval in approvals:
        world.use(approval)

    remove_only(world.ada)

    assert all(world.is_refused(approval) for approval in approvals)


def test_an_unused_approval_from_before_the_removal_stays_out(world: World) -> None:
    """Waystack hears of an approval at its first call only."""
    world.use(world.approve())
    unused = world.approve()
    remove_only(world.ada)
    world.move_back(timedelta(minutes=5))

    assert world.is_refused(unused, age=600)
    assert world.is_refused(unused)
    assert listed(world.ada) == []


@pytest.mark.parametrize("grant_type", [REFRESHED, None, 7])
def test_an_approval_first_seen_by_a_refreshed_token_after_a_removal_stays_out(
    world: World, grant_type: Any
) -> None:
    """It may be from before the removal: nobody knows, so it must be given again."""
    world.use(world.approve())
    unused = world.approve()
    world.service.up = False  # so its grant goes on
    remove_only(world.ada)
    world.move_back(timedelta(minutes=5))

    assert world.is_refused(unused, waystack_grant_type=grant_type)
    assert world.is_refused(unused)
    assert listed(world.ada) == []

    world.use(world.approve())
    of_bo = {**world.approve("bo"), "waystack_grant_type": grant_type}
    world.use(of_bo)  # who removed nothing


def test_an_approval_used_while_the_email_is_refused_is_removed_too(world: World) -> None:
    world.use(world.approve())
    sign_in(world.ada, world.service, {**ADA, "email_verified": False})
    meanwhile = world.approve()
    assert world.call(world.token(meanwhile)).json()["result"]["isError"] is True
    world.service.api_status = 500  # so its grant goes on
    remove_only(world.ada)
    world.move_back(timedelta(minutes=5))

    sign_in(world.ada, world.service)

    assert world.is_refused(meanwhile)
    assert world.is_refused(meanwhile, waystack_grant_type=REFRESHED)
    assert listed(world.ada) == []


def test_removing_twice_changes_nothing_more(world: World) -> None:
    world.use(world.approve())
    (shown,) = listed(world.ada)
    assert remove(world.ada, shown["id"]) == 204
    assert remove(world.ada, shown["id"]) == 204
    world.move_back(timedelta(minutes=5))
    again = world.approve()
    world.use(again)

    # An old page, still open: it must not say that the assistant has no access.
    refused = world.ada.delete(f"{API}/assistants/{shown['id']}")
    assert refused.status_code == 409
    assert refused.json()["type"] == "urn:waystack:problem:assistant-connected-again"

    world.use(again)
    remove_only(world.ada)
    assert world.is_refused(again)


def test_one_developer_cannot_remove_anothers_assistant(world: World) -> None:
    approval = world.approve()
    world.use(approval)
    (shown,) = listed(world.ada)

    assert remove(world.bo, shown["id"]) == 404
    assert remove(world.bo, 999_999) == 404
    world.use(approval)


def test_a_removal_needs_the_website_session_and_its_csrf_token(world: World) -> None:
    approval = world.approve()
    world.use(approval)
    (shown,) = listed(world.ada)
    address = f"{API}/assistants/{shown['id']}"

    refused = world.ada.delete(address, headers={HEADER_NAME: "wrong"})
    assert refused.status_code == 403
    stranger = hosted_browser(cast(FastAPI, world.ada.app))
    stranger.portal = world.ada.portal
    assert stranger.get(f"{API}/assistants").status_code == 401
    assert stranger.delete(address).status_code == 401
    bearer = {"Authorization": f"Bearer {world.token(approval)}"}  # an assistant's own
    assert world.ada.get(f"{API}/assistants", headers=bearer).status_code == 401
    assert world.ada.delete(address, headers=bearer).status_code == 401
    world.use(approval)


def test_someone_whose_email_is_refused_can_still_remove_an_assistant(world: World) -> None:
    approval = world.approve()
    world.use(approval)
    sign_in(world.ada, world.service, {**ADA, "email_verified": False})

    remove_only(world.ada)
    assert listed(world.ada) == []

    sign_in(world.ada, world.service)
    assert world.is_refused(approval)


def test_local_mode_has_no_connected_assistants(client: CsrfTestClient) -> None:
    create_developer(client)

    assert listed(client) == []
    assert remove(client, 1) == 404


# --- Tokens that do not say which approval they come from --------------------------------------


@pytest.mark.parametrize(
    "claims",
    [
        {"waystack_grant": None},
        {"waystack_grant": ""},
        {"waystack_grant": 7},
        {"waystack_grant": "x" * 256},
    ],
)
def test_a_token_that_does_not_name_its_approval_is_refused(
    world: World, claims: dict[str, Any], caplog: pytest.LogCaptureFixture
) -> None:
    """Else a removed assistant could come back with it."""
    for _ in range(3):
        assert world.is_refused(world.approve() | claims)

    assert listed(world.ada) == []
    (said,) = said_by_the_mcp_process(caplog)  # the operator hears of it, once
    assert said.levelno == logging.ERROR
    assert "custom token claims" in said.getMessage()


def said_by_the_mcp_process(caplog: pytest.LogCaptureFixture) -> list[logging.LogRecord]:
    return [record for record in caplog.records if record.name == "app.mcp.hosted"]


def test_the_operator_hears_of_a_script_without_the_grant_type(
    world: World, caplog: pytest.LogCaptureFixture
) -> None:
    for _ in range(3):
        world.use(world.approve() | {"waystack_grant_type": None})

    (said,) = said_by_the_mcp_process(caplog)
    assert said.levelno == logging.ERROR
    assert "custom token claims" in said.getMessage()


@pytest.mark.parametrize("client", [None, "", 7, "https://assistant.example.com/\x00", "x" * 2049])
def test_an_odd_client_is_refused_and_is_not_the_scripts_fault(
    world: World, client: Any, caplog: pytest.LogCaptureFixture
) -> None:
    for _ in range(3):
        assert world.is_refused(world.approve() | {"client_id": client})

    assert listed(world.ada) == []
    (said,) = said_by_the_mcp_process(caplog)
    assert said.levelno == logging.WARNING  # anyone can cause it: no alert
    assert "client_id" in said.getMessage()
    assert "custom token claims" not in said.getMessage()


# --- The download and the deletion -------------------------------------------------------------


def test_the_download_has_the_assistants_the_removed_ones_too(world: World) -> None:
    world.use(world.approve(client=OTHER_CLIENT))
    remove_only(world.ada)
    world.use(world.approve())
    world.use(world.approve("bo", "https://of-bo.example.com/client"))

    for address in ("/account/export", f"{API}/export"):
        file = world.ada.get(address)
        removed, connected = file.json()["connected_assistants"]
        assert (removed["client_id"], connected["client_id"]) == (OTHER_CLIENT, CLIENT)
        assert connected["name"] == "assistant.example.com"
        assert connected["first_used_at"] and connected["last_used_at"]
        assert removed["removed_at"] is not None
        assert connected["removed_at"] is None
        assert "of-bo" not in file.text


def test_deleting_the_account_deletes_its_assistants(world: World) -> None:
    mine, of_bo = world.approve(), world.approve("bo")
    world.use(mine)
    world.use(of_bo)
    sign_in(world.ada, world.service, prove=True)

    gone = world.ada.post(f"{API}/deletion", json={"confirmation": "delete everything"})

    assert gone.status_code == 200
    with Session(world.engine) as session:
        (left,) = session.exec(select(AssistantApproval)).all()
    assert left.grant_id == of_bo["waystack_grant"]
    assert "Sign in on the Waystack website" in world.call(world.token(mine)).text


# --- After a restored backup --------------------------------------------------------------------


def test_the_restore_step_ends_all_access_until_people_connect_again(world: World) -> None:
    """A removal made since the backup is lost with it, so the operator removes everything: the
    statement is the one in docs/hosting-requirements.md."""
    known, unused = world.approve(), world.approve()
    of_bo = world.approve("bo")
    for each in (known, of_bo):
        world.use(each)
    guide = (PROJECT_ROOT / "docs" / "hosting-requirements.md").read_text(encoding="utf-8")
    (statement,) = re.findall(r"`(UPDATE assistant_approval [^`]+)`", guide)

    with world.engine.begin() as connection:
        connection.execute(text(statement))

    assert listed(world.ada) == listed(world.bo) == []
    for each in (known, of_bo):
        assert world.is_refused(each)
        assert world.is_refused(each, waystack_grant_type=REFRESHED)
    assert world.is_refused(unused, waystack_grant_type=REFRESHED)
    world.move_back(timedelta(minutes=5))
    world.use(world.approve())


# --- The sign-in service is told too -----------------------------------------------------------


def test_the_sign_in_service_is_told_to_end_the_approvals(world: World) -> None:
    """It would otherwise give the assistant new tokens for months, which Waystack refuses."""
    approval = world.approve()
    world.use(approval)
    now = int(time.time())
    world.service.assistant_grants = {
        "ada": {
            "grant-1": (CLIENT, now - 60),
            "never-used": (CLIENT, now - 60),
            "other": (OTHER_CLIENT, now - 60),
            "just-approved-again": (CLIENT, now + 60),
        },
        "bo": {"of-bo": (CLIENT, now - 60)},
    }

    remove_only(world.ada)

    assert world.service.assistant_grants["ada"].keys() == {"other", "just-approved-again"}
    assert world.service.assistant_grants["bo"].keys() == {"of-bo"}


@pytest.mark.parametrize("status", [401, 403, 500])
def test_a_sign_in_service_that_refuses_is_only_logged(
    world: World, status: int, caplog: pytest.LogCaptureFixture
) -> None:
    approval = world.approve()
    world.use(approval)
    world.service.api_status = status

    remove_only(world.ada)

    assert world.is_refused(approval)
    (said,) = (r for r in caplog.records if r.name == "app.your_account")
    assert said.levelno == logging.WARNING
    for private in ("ada", CLIENT, "grant-1", "test-api-token"):
        assert private not in said.getMessage()
