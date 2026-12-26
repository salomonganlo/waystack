"""Deleting a person at the sign-in service, a self-hosted Logto, through its Management API.

    users = LogtoUsers(keys, http, app_id=..., app_secret=...)
    await users.delete(subject)  # or `RemovalFailed`: try again later

A machine-to-machine application of its own asks for one access token for each deletion, and
the token is not kept. No error message or log line here repeats a token, a secret or a subject.
"""

import asyncio
from base64 import b64encode
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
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
TIMEOUT_SECONDS = 10  # for the token and the deletion together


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


class LogtoUsers:
    """The people of the sign-in service, for deleting one."""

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
            await self._delete(subject, (await self._token()).access_token)

    async def check_access(self) -> None:
        """Raise `ManagementAccessRefused` when the application cannot delete anyone: its ID
        or secret is wrong, or its role has neither permission. It deletes nothing."""
        async with self._answering():
            granted = (await self._token()).scope or ""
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

    async def _token(self) -> _TokenAnswer:
        address = (await self._keys.discovery()).token_endpoint
        if address is None:
            raise UntrustedAnswer("no token endpoint is known")
        request = self._http.build_request(
            "POST",
            address,
            data={
                "grant_type": "client_credentials",
                "resource": MANAGEMENT_API,
                "scope": SCOPE,
            },
            headers={"Authorization": self._authorization},
        )
        answer = await read_document(self._http, request)
        return _TokenAnswer.model_validate_json(answer)

    async def _delete(self, subject: str, token: str) -> None:
        request = self._http.build_request(
            "DELETE",
            f"{self._users}/{quote(subject, safe='')}",
            headers={
                "Authorization": f"Bearer {token}",
                "Accept": "application/json",
                "Accept-Encoding": "identity",
            },
        )
        response = await self._http.send(request, stream=True, follow_redirects=False)
        try:
            if response.status_code == HTTPStatus.NOT_FOUND:
                _NoSuchUser.model_validate_json(await read_body(response))
                return
            response.raise_for_status()
            if response.status_code != HTTPStatus.NO_CONTENT:
                raise UntrustedAnswer("not the answer to a deletion")
        finally:
            await response.aclose()
