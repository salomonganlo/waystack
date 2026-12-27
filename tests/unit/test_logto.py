"""Deleting a person at the sign-in service (#262), or ending what they allowed an assistant (#303):
what counts as done, and what as failed."""

import asyncio
import json
import logging
from datetime import UTC, datetime

import httpx
import pytest

from app.auth.logto import (
    LogtoUsers,
    ManagementAccessRefused,
    RemovalFailed,
    SignInServiceUnavailable,
)
from app.auth.tokens import IssuerKeys
from tests.hosted import API_TOKEN, APP_ID, APP_SECRET, ISSUER, FakeSignInService


def delete(service: FakeSignInService, subject: str = "ada", secret: str = APP_SECRET) -> None:
    async def run() -> None:
        async with httpx.AsyncClient(transport=httpx.MockTransport(service.answer)) as http:
            keys = IssuerKeys(ISSUER, http)
            await LogtoUsers(keys, http, app_id=APP_ID, app_secret=secret).delete(subject)
            await keys.aclose()

    asyncio.run(run())


def test_a_person_is_deleted_with_a_token_of_the_application() -> None:
    service = FakeSignInService(users={"ada", "bo"})

    delete(service)

    assert service.users == {"bo"}
    assert service.requests[-1] == "/api/users/ada"


def test_someone_who_is_not_there_is_done() -> None:
    delete(FakeSignInService())


def test_a_subject_cannot_name_another_address() -> None:
    service = FakeSignInService(users={"ada"})

    delete(service, "../roles/ada?x=1")

    assert service.users == {"ada"}
    assert service.requests[-1].startswith("/api/users/")


@pytest.mark.parametrize(
    ("status", "body", "failure"),
    [
        (404, b"<h1>Not found</h1>", SignInServiceUnavailable),  # a proxy's, not Logto's
        (404, b'{"code": "entity.relation_foreign_key_not_found"}', SignInServiceUnavailable),
        (200, b"<h1>Welcome</h1>", SignInServiceUnavailable),
        (302, b"", SignInServiceUnavailable),
        (429, b"", SignInServiceUnavailable),
        (500, b"", SignInServiceUnavailable),
        (401, b"", ManagementAccessRefused),
        (403, b"{}", ManagementAccessRefused),
    ],
)
def test_any_other_answer_is_a_failure(
    status: int, body: bytes, failure: type[RemovalFailed]
) -> None:
    service = FakeSignInService(users={"ada"}, api_status=status, api_body=body)

    with pytest.raises(failure):
        delete(service)


def test_a_service_that_is_down_or_refuses_the_secret_is_a_failure() -> None:
    with pytest.raises(SignInServiceUnavailable):
        delete(FakeSignInService(up=False))
    with pytest.raises(ManagementAccessRefused):
        delete(FakeSignInService(), secret="test-other")


def test_no_failure_repeats_who_or_a_secret(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG, logger="app")
    service = FakeSignInService(api_status=500, api_body=b"secret detail about ada-subject")

    with pytest.raises(RemovalFailed) as failed:
        delete(service, "ada-subject")

    said = f"{failed.value!r} {caplog.text}"
    for private in ("ada-subject", API_TOKEN, APP_SECRET, "secret detail"):
        assert private not in said


@pytest.mark.parametrize("token", ["", "with space", "t\u00f6ken", "line\nbreak"])
def test_a_token_that_no_header_can_carry_is_a_failure(token: str) -> None:
    body = json.dumps({"access_token": token, "scope": "all"}).encode()

    with pytest.raises(SignInServiceUnavailable):
        delete(FakeSignInService(users={"ada"}, token_body=body))


def check(service: FakeSignInService, secret: str = APP_SECRET) -> None:
    async def run() -> None:
        async with httpx.AsyncClient(transport=httpx.MockTransport(service.answer)) as http:
            keys = IssuerKeys(ISSUER, http)
            await LogtoUsers(keys, http, app_id=APP_ID, app_secret=secret).check_access()
            await keys.aclose()

    asyncio.run(run())


def test_the_access_can_be_checked_without_deleting_anyone() -> None:
    service = FakeSignInService(users={"ada"})
    check(service)
    assert service.users == {"ada"}
    assert not any(path.startswith("/api/") for path in service.requests)

    with pytest.raises(ManagementAccessRefused):
        check(service, secret="test-other")
    for scope in ({}, {"scope": "read:users"}):  # a role without either permission
        body = json.dumps({"access_token": "test-token", **scope}).encode()
        with pytest.raises(ManagementAccessRefused):
            check(FakeSignInService(token_body=body))
    with pytest.raises(SignInServiceUnavailable):
        check(FakeSignInService(up=False))


# --- Ending what someone allowed an assistant (#303) -------------------------------------------

CLIENT = "https://assistant.example.com/client.json"
UNTIL = datetime(2026, 12, 27, 12, tzinfo=UTC)
BEFORE = int(UNTIL.timestamp()) - 60


def end_grants(service: FakeSignInService, subject: str = "ada") -> None:
    async def run() -> None:
        async with httpx.AsyncClient(transport=httpx.MockTransport(service.answer)) as http:
            keys = IssuerKeys(ISSUER, http)
            users = LogtoUsers(keys, http, app_id=APP_ID, app_secret=APP_SECRET)
            await users.end_grants(subject, CLIENT, until=UNTIL)
            await keys.aclose()

    asyncio.run(run())


def test_the_grants_of_one_client_up_to_then_are_ended() -> None:
    of_ada = {
        "a/b": (CLIENT, BEFORE),
        "later": (CLIENT, BEFORE + 120),
        "other": ("https://other.example.com", BEFORE),
    }
    service = FakeSignInService(assistant_grants={"ada": of_ada})

    end_grants(service, "ada")
    end_grants(service, "nobody")

    assert of_ada.keys() == {"later", "other"}


def test_a_grant_that_is_gone_already_is_done() -> None:
    service = FakeSignInService(assistant_grants={"ada": {"gone": (CLIENT, BEFORE)}})
    answer = service.answer

    def gone_meanwhile(request: httpx.Request) -> httpx.Response:
        if request.method == "DELETE":
            service.assistant_grants["ada"].clear()
        return answer(request)

    service.answer = gone_meanwhile

    end_grants(service)


@pytest.mark.parametrize(
    ("status", "body", "failure"),
    [
        (403, b"{}", ManagementAccessRefused),  # a role that may only delete people
        (404, b"<h1>Not found</h1>", SignInServiceUnavailable),
        (200, b'{"grants": [{"id": 1}]}', SignInServiceUnavailable),
        (500, b"", SignInServiceUnavailable),
    ],
)
def test_any_other_answer_about_grants_is_a_failure(
    status: int, body: bytes, failure: type[RemovalFailed]
) -> None:
    with pytest.raises(failure):
        end_grants(FakeSignInService(api_status=status, api_body=body))
