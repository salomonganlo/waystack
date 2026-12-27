"""Signing in on the hosted site: Waystack is the OpenID Connect client of the sign-in service.

    address, pending = await sign_in.start()  # send the browser there; keep `pending` for it
    person = await sign_in.finish(code, pending)  # when it comes back with a code
    address = await sign_in.sign_out_address()  # ends the service's own session too

Authorization code flow with PKCE, `state` and `nonce`. The service's tokens never leave
`finish`: the browser gets a session of ours (`app/accounts.py`). No error message or log line
here repeats a code, a token, a secret or a claim.
"""

import asyncio
import hashlib
import logging
import secrets
import time
from base64 import b64encode, urlsafe_b64encode
from datetime import UTC, datetime
from hmac import compare_digest
from typing import Any, Self
from urllib.parse import quote_plus

import httpx
from pydantic import BaseModel, ValidationError

from app.accounts import MAX_SUBJECT, Person
from app.auth.tokens import (
    CLOCK_SKEW_SECONDS,
    InvalidToken,
    IssuerKeys,
    SigningKeysUnavailable,
    UntrustedAnswer,
    read_document,
    verified_id_claims,
)

logger = logging.getLogger(__name__)

SCOPE = "openid profile email"
CALLBACK_PATH = "/auth/callback"
MAX_PENDING_SECONDS = 30 * 60  # signing up, with an email to wait for, fits in
EXCHANGE_TIMEOUT_SECONDS = 10
MAX_CODE_LENGTH = 4096


MOVED = "moved"
PROVE = "prove"
"""In the query of the login page: the person has to prove again who they are."""
WEBSITE = "website"
"""In the query of the login page and of a sign-out: the React website sent them, so they get
back to it. Only this yes or no, never an address: nobody can choose where a sign-in leads."""


class SignInError(Exception):
    """The sign-in did not work."""


class SignInUnavailable(SignInError):
    """The sign-in service does not answer, or not as it should: try again later."""


class SignInRefused(SignInError):
    """This sign-in is not valid (any more): start a new one."""


class PendingSignIn(BaseModel):
    """A sign-in that a browser started: kept in its signed cookie, for one callback."""

    state: str
    nonce: str
    verifier: str
    started_at: float
    prove: bool = False  # the service must ask who they are, even when it knows
    website: bool = False  # started on the React website: it ends there

    @classmethod
    def new(cls, *, prove: bool = False, website: bool = False) -> Self:
        return cls(
            prove=prove,
            website=website,
            state=secrets.token_urlsafe(32),
            nonce=secrets.token_urlsafe(32),
            verifier=secrets.token_urlsafe(48),
            started_at=time.time(),
        )

    @classmethod
    def read(cls, stored: object) -> Self | None:
        """The pending sign-in as the cookie holds it; None without a usable one."""
        try:
            return cls.model_validate(stored)
        except ValidationError:
            return None

    def answers(self, state: str) -> bool:
        """Whether a callback with this `state` belongs to this sign-in."""
        return compare_digest(state.encode(), self.state.encode())

    @property
    def expired(self) -> bool:
        return not 0 <= time.time() - self.started_at <= MAX_PENDING_SECONDS

    @property
    def challenge(self) -> str:
        """The PKCE S256 code challenge (RFC 7636)."""
        digest = hashlib.sha256(self.verifier.encode()).digest()
        return urlsafe_b64encode(digest).rstrip(b"=").decode()


def _proof(claims: dict[str, Any], pending: PendingSignIn) -> datetime:
    """When the person proved who they are, after this sign-in started. Someone at a computer
    left signed in could take the request for a proof out of the address, so without a new one
    the sign-in is refused."""
    proved = claims.get("auth_time")
    if (
        not isinstance(proved, int | float)
        or not pending.started_at - CLOCK_SKEW_SECONDS <= proved <= time.time() + CLOCK_SKEW_SECONDS
    ):
        logger.warning("Sign-in refused: the service did not ask again who it is")
        raise SignInRefused("Not a new proof of who it is")
    return datetime.fromtimestamp(proved, UTC)


def _name(host: str) -> str:
    return host.partition(":")[0].lower()


class _TokenAnswer(BaseModel):
    """The one part of the token endpoint's answer that is used."""

    id_token: str


class SignIn:
    """The sign-in service, for the website at `public_url`."""

    def __init__(
        self,
        keys: IssuerKeys,
        http: httpx.AsyncClient,
        *,
        client_id: str,
        client_secret: str,
        public_url: str,
    ) -> None:
        self.issuer = keys.issuer
        self.public_url = public_url
        self._keys = keys
        self._http = http
        self._client_id = client_id
        self._client_secret = client_secret
        self._callback = f"{public_url}{CALLBACK_PATH}"

    async def start(
        self, *, prove: bool = False, website: bool = False
    ) -> tuple[str, PendingSignIn]:
        """Where to send the browser, and what to keep for its callback. With `prove`, the
        service asks who they are even when it knows, and says when they answered."""
        pending = PendingSignIn.new(prove=prove, website=website)
        address = await self._endpoint("authorization_endpoint")
        parameters = {
            "response_type": "code",
            "client_id": self._client_id,
            "redirect_uri": self._callback,
            "scope": SCOPE,
            "state": pending.state,
            "nonce": pending.nonce,
            "code_challenge": pending.challenge,
            "code_challenge_method": "S256",
            # `max_age` makes it state the time of the proof (`auth_time`), which is checked.
            **({"prompt": "login", "max_age": str(MAX_PENDING_SECONDS)} if prove else {}),
        }
        return str(httpx.URL(address).copy_merge_params(parameters)), pending

    async def finish(self, code: str, pending: PendingSignIn) -> Person:
        """Who signed in, or `SignInRefused` or `SignInUnavailable`."""
        if not code or len(code) > MAX_CODE_LENGTH:
            raise SignInRefused("No usable code")
        id_token = await self._exchange(code, pending)
        try:
            claims = await verified_id_claims(
                self._keys, id_token, client_id=self._client_id, nonce=pending.nonce
            )
        except InvalidToken as error:
            logger.warning("Sign-in refused: %s", error)
            raise SignInRefused("The ID token is not valid") from None
        except SigningKeysUnavailable:
            raise SignInUnavailable("The signing keys are not known") from None
        subject, email, name = claims["sub"], claims.get("email"), claims.get("name")
        if len(subject) > MAX_SUBJECT or not subject.isprintable():
            raise SignInRefused("The ID token has an unusable subject")
        proved_at = _proof(claims, pending) if pending.prove else None
        return Person(
            issuer=self.issuer,
            subject=subject,
            email=email if isinstance(email, str) else None,
            email_verified=claims.get("email_verified") is True,
            name=name if isinstance(name, str) else None,
            proved_at=proved_at,
        )

    async def sign_out_address(self) -> str:
        """Where the service ends its own session and sends the browser back to the start page.
        `client_id` stands in for the ID token, which is not kept."""
        address = await self._endpoint("end_session_endpoint")
        parameters = {
            "client_id": self._client_id,
            "post_logout_redirect_uri": f"{self.public_url}/",
        }
        return str(httpx.URL(address).copy_merge_params(parameters))

    def login_page(self, *, prove: bool = False, website: bool = False) -> str:
        """The site's own login page. The query says that the browser was already moved."""
        asked = [MOVED, *([PROVE] if prove else []), *([WEBSITE] if website else [])]
        return f"{self.public_url}/auth/login?" + "&".join(f"{name}=1" for name in asked)

    def is_at_home(self, host: str) -> bool:
        """Whether a `Host` header names the website's own address. The port does not count, as
        it does not for cookies: `:443` is the same place."""
        return _name(host) == _name(self.public_url.partition("://")[2])

    async def _endpoint(self, name: str) -> str:
        try:
            address = getattr(await self._keys.discovery(), name)
        except SigningKeysUnavailable:
            address = None
        if address is None:
            raise SignInUnavailable(f"No {name} is known")
        return address

    async def _exchange(self, code: str, pending: PendingSignIn) -> str:
        """Trade the code for the ID token. The other tokens of the answer are dropped unread."""
        # RFC 6749 2.3.1: both parts are form-encoded before Basic joins them.
        credentials = f"{quote_plus(self._client_id)}:{quote_plus(self._client_secret)}"
        request = self._http.build_request(
            "POST",
            await self._endpoint("token_endpoint"),
            data={
                "grant_type": "authorization_code",
                "code": code,
                "redirect_uri": self._callback,
                "code_verifier": pending.verifier,
            },
            headers={"Authorization": f"Basic {b64encode(credentials.encode()).decode()}"},
        )
        try:
            async with asyncio.timeout(EXCHANGE_TIMEOUT_SECONDS):
                answer = await read_document(self._http, request)
            return _TokenAnswer.model_validate_json(answer).id_token
        except httpx.HTTPStatusError as error:
            status = error.response.status_code
            if status == 400:  # the code was used, is old or is made up
                logger.warning("The token endpoint refused a code")
                raise SignInRefused("The code was refused") from None
            # 401: OIDC_CLIENT_ID or OIDC_CLIENT_SECRET is wrong. Only we can mend that.
            logger.error("The token endpoint answered %s", status)
        except (httpx.HTTPError, TimeoutError, UntrustedAnswer, ValidationError) as error:
            logger.warning("The token endpoint gave no usable answer: %s", type(error).__name__)
        raise SignInUnavailable("The code could not be traded")
