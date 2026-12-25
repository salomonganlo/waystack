"""Check an access token without asking the issuer: who issued it, for whom, until when.

    keys = IssuerKeys(issuer, http)  # one per issuer; `await keys.aclose()` at shutdown
    verifier = TokenVerifier(keys, audience=api_url)

    token = await verifier.verify(bearer)  # InvalidToken -> 401, SigningKeysUnavailable -> 503
    token.require("waystack:write")  # MissingScope -> 403

No error message or log line here repeats a token or its claims.
"""

import asyncio
import logging
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from ipaddress import ip_address
from typing import Any

import httpx
import jwt
from pydantic import BaseModel

logger = logging.getLogger(__name__)

# Public-key signatures only: `none` and the shared-secret HMAC family are never valid here.
ALGORITHMS = frozenset({"ES256", "ES384", "ES512", "RS256", "PS256"})
CLOCK_SKEW_SECONDS = 5
MAX_TOKEN_LENGTH = 16_384  # in characters

MAX_AGE_SECONDS = 5 * 60
MIN_INTERVAL_SECONDS = 10
MAX_OUTAGE_SECONDS = 24 * 60 * 60  # so that a revoked key cannot live on
DOWNLOAD_TIMEOUT_SECONDS = 5  # for both documents together
MAX_DOCUMENT_BYTES = 256_000


class TokenError(Exception):
    """The request may not go on; `str(error)` is safe to log and to send to the client."""


class InvalidToken(TokenError):
    """Not a valid access token for this API (401)."""


class SigningKeysUnavailable(TokenError):
    """The issuer's current keys are not known, so this token cannot be judged now (503)."""


class MissingScope(TokenError):
    """A valid token that does not allow this action (403)."""

    def __init__(self, required: frozenset[str]) -> None:
        super().__init__("The access token does not have the required scope")
        self.required = required


@dataclass(frozen=True, slots=True)
class AccessToken:
    """What a verified token says; `subject` is the person's ID at the issuer."""

    subject: str = field(repr=False)  # identifies a person: keep it out of logs
    scopes: frozenset[str]

    def require(self, *scopes: str) -> None:
        """Raise `MissingScope` unless the token has all of `scopes` (name at least one)."""
        if not scopes:
            raise ValueError("Name at least one scope to require")
        required = frozenset(scopes)
        if not required <= self.scopes:
            raise MissingScope(required)


class _Discovery(BaseModel):
    issuer: str
    jwks_uri: str


class _KeySet(BaseModel):
    keys: list[Any]  # read one by one: an odd key must not spoil the others


class _UntrustedAnswer(Exception):
    """The issuer answered with something we must not use."""


class IssuerKeys:
    """The issuer's public signing keys, found through its discovery document and kept in memory.

    They are downloaded again after `MAX_AGE_SECONDS` or when a token names an unknown key, at
    most once every `MIN_INTERVAL_SECONDS`, so made-up key IDs cannot flood the issuer. While
    the issuer is down the known keys stay in use, for at most `MAX_OUTAGE_SECONDS`.

    What a client with an unknown key ID sees: 401 when a key set downloaded for its request
    lacks the key; 503 when that download failed or it is too soon for another one, because the
    key may be new. Trying again after `MIN_INTERVAL_SECONDS` settles it. Known keys go on
    working meanwhile.

    Create one per issuer, share it between verifiers, and `aclose()` it before `http`, which
    must not add credentials to its requests.
    """

    def __init__(
        self,
        issuer: str,
        http: httpx.AsyncClient,
        *,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.issuer = issuer
        self._origin = _safe_origin(issuer)
        self._http = http
        self._clock = clock
        self._keys: dict[str, jwt.PyJWK] = {}
        self._downloaded_at = float("-inf")
        self._tried_at = float("-inf")
        self._refreshing: asyncio.Task[bool] | None = None

    async def find(self, key_id: str) -> jwt.PyJWK | None:
        """Return the key with that ID, or None when a fresh key set does not have it.

        Raises `SigningKeysUnavailable` when it is not known whether the issuer has the key.
        """
        refresh_is_due = self._refresh_is_due(key_id)
        if not refresh_is_due and (key := self._usable_keys().get(key_id)):
            return key
        refreshed = await self._refreshed(start=refresh_is_due)
        if key := self._usable_keys().get(key_id):
            return key
        if not refreshed:
            raise SigningKeysUnavailable("Access tokens cannot be checked right now")
        return None

    async def aclose(self) -> None:
        """Stop a running download; requests that wait for it get `SigningKeysUnavailable`."""
        if self._refreshing and not self._refreshing.done():
            self._refreshing.cancel()
            await asyncio.wait({self._refreshing})

    async def _refreshed(self, *, start: bool) -> bool:
        """Wait for the running download, if any (or `start` one): did it bring new keys?

        The download is a task of its own, shared by all who wait: `asyncio.wait` leaves it
        running when a waiting request is cancelled.
        """
        running = self._refreshing
        if running is None or running.done():
            if not start:
                return False
            running = self._refreshing = asyncio.create_task(self._refresh())
        await asyncio.wait({running})
        return not running.cancelled() and running.result()

    def _usable_keys(self) -> dict[str, jwt.PyJWK]:
        age = self._clock() - self._downloaded_at
        return self._keys if age <= MAX_OUTAGE_SECONDS else {}

    def _refresh_is_due(self, key_id: str) -> bool:
        now = self._clock()
        wanted = key_id not in self._keys or now - self._downloaded_at > MAX_AGE_SECONDS
        return wanted and now - self._tried_at >= MIN_INTERVAL_SECONDS

    async def _refresh(self) -> bool:
        self._tried_at = started_at = self._clock()
        try:
            async with asyncio.timeout(DOWNLOAD_TIMEOUT_SECONDS):
                self._keys = await self._download()
        except Exception as error:  # whatever went wrong, the known keys must stay in use
            logger.warning("Signing keys not refreshed: %s", type(error).__name__)
            return False
        self._downloaded_at = started_at
        return True

    async def _download(self) -> dict[str, jwt.PyJWK]:
        url = f"{self.issuer.rstrip('/')}/.well-known/openid-configuration"
        discovery = _Discovery.model_validate_json(await self._get(url))
        if discovery.issuer != self.issuer:
            raise _UntrustedAnswer("the discovery document is for another issuer")
        # The issuer's own origin is https (or this machine), so the keys' address is too.
        if _origin(httpx.URL(discovery.jwks_uri)) != self._origin:
            raise _UntrustedAnswer("the keys are not on the issuer's origin")
        key_set = _KeySet.model_validate_json(await self._get(discovery.jwks_uri))
        signing_keys = [key for data in key_set.keys if (key := _signing_key(data))]
        keys = {key.key_id: key for key in signing_keys if isinstance(key.key_id, str)}
        if not keys:
            raise _UntrustedAnswer("no key can be used")
        return keys

    async def _get(self, url: str) -> bytes:
        # Uncompressed, so that a small answer cannot unpack into a huge one.
        headers = {"Accept": "application/json", "Accept-Encoding": "identity"}
        body = bytearray()
        async with self._http.stream(
            "GET", url, headers=headers, follow_redirects=False
        ) as response:
            response.raise_for_status()  # a redirect is an error too
            async for chunk in response.aiter_raw():
                body += chunk
                if len(body) > MAX_DOCUMENT_BYTES:
                    raise _UntrustedAnswer("the answer is too large")
        return bytes(body)


def _signing_key(data: Any) -> jwt.PyJWK | None:
    """The published key, or None when it is not one that can sign our tokens."""
    try:
        key = jwt.PyJWK(data)
    except Exception:  # PyJWT raises almost anything for an odd key, not only its own errors
        return None
    usable = key.algorithm_name in ALGORITHMS and key.public_key_use in (None, "sig")
    return key if usable else None


def _origin(url: httpx.URL) -> tuple[str, str, int | None]:
    return url.scheme, url.host, url.port


def _safe_origin(issuer: str) -> tuple[str, str, int | None]:
    """The issuer's origin; `ValueError` unless it is https, or http on this machine."""
    url = httpx.URL(issuer)
    safe = url.scheme == "https" or (url.scheme == "http" and _is_loopback(url.host))
    if not (safe and url.host) or url.query or url.fragment:
        raise ValueError("The issuer must be an https address (http only on this machine)")
    return _origin(url)


def _is_loopback(host: str) -> bool:
    try:
        return ip_address(host).is_loopback
    except ValueError:  # a name, not an address
        return host == "localhost"


class TokenVerifier:
    """Accepts only unexpired tokens that the issuer of `keys` signed for `audience` alone."""

    def __init__(self, keys: IssuerKeys, *, audience: str) -> None:
        if not audience.strip():
            raise ValueError("The audience must not be empty")
        self._audience = audience
        self._keys = keys

    async def verify(self, token: str) -> AccessToken:
        """Return what the token says, or raise `InvalidToken` or `SigningKeysUnavailable`."""
        try:
            claims = await self._claims(token)
        except (jwt.PyJWTError, ValueError) as error:  # ValueError: text that is not UTF-8
            # The kind of error only: PyJWT's own messages can quote the token.
            raise InvalidToken(f"Access token refused: {type(error).__name__}") from None
        scope = claims.get("scope")
        return AccessToken(
            subject=claims["sub"],
            scopes=frozenset(scope.split()) if isinstance(scope, str) else frozenset(),
        )

    async def _claims(self, token: str) -> dict[str, Any]:
        if len(token) > MAX_TOKEN_LENGTH:
            raise InvalidToken("Access token too long")
        header = jwt.get_unverified_header(token)
        # RFC 9068: tells an access token apart from an ID token.
        if str(header.get("typ")).lower().removeprefix("application/") != "at+jwt":
            raise InvalidToken("Not an access token")
        if not (key_id := header.get("kid")):
            raise InvalidToken("Access token without a key ID")
        key = await self._keys.find(key_id)
        if key is None:
            raise InvalidToken("Access token signed with an unknown key")
        claims = jwt.decode(
            token,
            key,
            algorithms=[key.algorithm_name],  # the key's own algorithm, not the token's choice
            issuer=self._keys.issuer,
            audience=self._audience,
            leeway=CLOCK_SKEW_SECONDS,
            options={
                "require": ["exp", "iat", "iss", "aud", "sub"],
                "enforce_minimum_key_length": True,
            },
        )
        # PyJWT accepts a token for several audiences if ours is one of them; we do not.
        if claims["aud"] not in (self._audience, [self._audience]):
            raise InvalidToken("Access token also issued for another API")
        if not claims["sub"].strip():
            raise InvalidToken("Access token without a subject")
        return claims
