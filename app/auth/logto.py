"""Deleting a person, or ending what they allowed an assistant, at the sign-in service, a
self-hosted Logto, through its Management API.

    users = LogtoUsers(keys, http, app_id=..., app_secret=...)
    await users.delete(subject)  # or `RemovalFailed`: try again later
    await users.end_grants(subject, client_id, until=now)  # the same

A machine-to-machine application of its own asks for one access token for each of these, and
the token is not kept. No error message or log line here repeats a token, a secret or a subject.
"""

import asyncio
from base64 import b64encode
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from datetime import datetime
from http import HTTPStatus
from typing import Literal
from urllib.parse import quote, quote_plus

import httpx
from pydantic import BaseModel, Field, ValidationError

from app.auth.tokens import (
    IssuerKeys,
    SigningKeysUnavailable,
    UntrustedAnswer,
    read_body,
    read_document,
)

ISSUER_PATH = "/oidc"  # after Logto's own address; its API is at /api there
MANAGEMENT_API = "https://default.logto.app/api"
"""How a self-hosted Logto names its Management API: a name, never an address we call."""
SCOPE = "all delete:users"
"""Logto grants those of the two that the application's role has. `delete:users` is all we need,
but 1.47.0 still refuses a token without `all` (docs/hosting-requirements.md)."""
GRANTS_SCOPE = "all read:users update:users"
"""The same for reading and ending grants. A role with `delete:users` alone cannot do it, which
only means that Logto is not told (ADR 0007)."""
TIMEOUT_SECONDS = 10  # for the token and what it is for, together


class RemovalFailed(Exception):
    """The person may still exist at the sign-in service. The class says why, and is all that
    is ever stored or logged."""


class SignInServiceUnavailable(RemovalFailed):
    """No answer, or not one we can use: it is down, or its address is wrong."""


class ManagementAccessRefused(RemovalFailed):
    """The application's ID, secret or role is wrong: only the operator can mend that."""


class _TokenAnswer(BaseModel):
    access_token: str = Field(pattern=r"^[!-~]+$")  # what a header can carry
    scope: str | None = None  # the permissions granted: none, when Logto leaves it out


class _NoSuchUser(BaseModel):
    """Logto's answer for someone who is not there. A proxy's 404 page, or Logto's for an
    unknown address, says nothing about the person."""

    code: Literal["entity.not_found"]


class _GrantDetails(BaseModel):
    client_id: str = Field(alias="clientId")
    issued_at: float = Field(alias="iat")


class _Grant(BaseModel):
    """What someone allowed one client, at one time."""

    id: str
    payload: _GrantDetails


class _Grants(BaseModel):
    grants: list[_Grant]


class _NoSuchGrant(BaseModel):
    """Logto's answer for a grant that is gone already."""

    code: Literal["oidc.invalid_grant"]


class LogtoUsers:
    """The people of the sign-in service, for deleting one or ending their grants."""

    def __init__(
        self, keys: IssuerKeys, http: httpx.AsyncClient, *, app_id: str, app_secret: str
    ) -> None:
        self.issuer = keys.issuer
        self._keys = keys
        self._http = http
        # RFC 6749 2.3.1: both parts are form-encoded before Basic joins them.
        credentials = f"{quote_plus(app_id)}:{quote_plus(app_secret)}"
        self._authorization = f"Basic {b64encode(credentials.encode()).decode()}"
        self._users = f"{keys.issuer.removesuffix(ISSUER_PATH)}/api/users"

    async def delete(self, subject: str) -> None:
        """Delete the person, with their sessions and grants there. Someone who is not there
        (any more) is fine; anything else raises `RemovalFailed`."""
        async with self._answering():
            await self._delete(self._address(subject), await self._token(SCOPE), _NoSuchUser)

    async def end_grants(self, subject: str, client_id: str, *, until: datetime) -> None:
        """End each grant of this client that the person gave up to `until`, with its refresh
        tokens; a later one is a new approval. Anything unexpected raises `RemovalFailed`."""
        grants = f"{self._address(subject)}/grants"
        async with self._answering():
            token = await self._token(GRANTS_SCOPE)
            request = self._http.build_request("GET", grants, headers=_bearer(token))
            answer = await read_document(self._http, request)
            for grant in _Grants.model_validate_json(answer).grants:
                given = grant.payload
                if given.client_id == client_id and given.issued_at <= until.timestamp():
                    address = f"{grants}/{quote(grant.id, safe='')}"
                    await self._delete(address, token, _NoSuchGrant)

    async def check_access(self) -> None:
        """Raise `ManagementAccessRefused` when the application cannot delete anyone: its ID
        or secret is wrong, or its role has neither permission. It deletes nothing."""
        async with self._answering():
            granted = (await self._token(SCOPE)).scope or ""
        if set(granted.split()).isdisjoint(SCOPE.split()):
            raise ManagementAccessRefused

    @asynccontextmanager
    async def _answering(self) -> AsyncGenerator[None]:
        """Turn whatever goes wrong with the service into a `RemovalFailed`."""
        try:
            async with asyncio.timeout(TIMEOUT_SECONDS):
                yield
        except httpx.HTTPStatusError as error:
            if error.response.status_code in (400, 401, 403):
                raise ManagementAccessRefused from None
            raise SignInServiceUnavailable from None
        except (
            httpx.HTTPError,
            TimeoutError,
            SigningKeysUnavailable,
            UntrustedAnswer,
            ValidationError,
        ):
            raise SignInServiceUnavailable from None

    async def _token(self, scope: str) -> _TokenAnswer:
        address = (await self._keys.discovery()).token_endpoint
        if address is None:
            raise UntrustedAnswer("no token endpoint is known")
        request = self._http.build_request(
            "POST",
            address,
            data={
                "grant_type": "client_credentials",
                "resource": MANAGEMENT_API,
                "scope": scope,
            },
            headers={"Authorization": self._authorization},
        )
        answer = await read_document(self._http, request)
        return _TokenAnswer.model_validate_json(answer)

    def _address(self, subject: str) -> str:
        return f"{self._users}/{quote(subject, safe='')}"

    async def _delete(self, address: str, token: _TokenAnswer, gone: type[BaseModel]) -> None:
        """Delete what is at the address; `gone` is Logto's answer when it is not there."""
        request = self._http.build_request(
            "DELETE",
            address,
            headers=_bearer(token) | {"Accept": "application/json", "Accept-Encoding": "identity"},
        )
        response = await self._http.send(request, stream=True, follow_redirects=False)
        try:
            if response.status_code == HTTPStatus.NOT_FOUND:
                gone.model_validate_json(await read_body(response))
                return
            response.raise_for_status()
            if response.status_code != HTTPStatus.NO_CONTENT:
                raise UntrustedAnswer("not the answer to a deletion")
        finally:
            await response.aclose()


def _bearer(token: _TokenAnswer) -> dict[str, str]:
    return {"Authorization": f"Bearer {token.access_token}"}
