"""Check a token without asking the issuer: who issued it, for whom, until when.

    keys = IssuerKeys(issuer, http)  # one per issuer; `await keys.aclose()` at shutdown
    verifier = TokenVerifier(keys, audience=api_url)

    token = await verifier.verify(bearer)  # InvalidToken -> 401, SigningKeysUnavailable -> 503
    token.require("waystack:write")  # MissingScope -> 403

An ID token, which the website's own sign-in gets (`app/auth/sign_in.py`), goes through the same
checks with `verified_id_claims`.

No error message or log line here repeats a token or its claims.
"""

import asyncio
import logging
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from hmac import compare_digest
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
GRANT_CLAIM = "waystack_grant"
"""Which approval of a client a token comes from, the same after each refresh. OAuth has no claim
for it: a script in Logto adds it (docs/hosting-requirements.md, ADR 0007)."""
GRANT_TYPE_CLAIM = "waystack_grant_type"
"""How the token was got, by the same script."""
FIRST_GRANT_TYPE = "authorization_code"
"""That claim in the token a person's approval brings; a refreshed one says more."""
MAX_CLIENT_ID = 2048  # an address, for a client that nobody registered; Logto's own limit
MAX_GRANT_ID = 255

MAX_AGE_SECONDS = 5 * 60
MIN_INTERVAL_SECONDS = 10
MAX_OUTAGE_SECONDS = 24 * 60 * 60  # so that a revoked key cannot live on
DOWNLOAD_TIMEOUT_SECONDS = 5  # for both documents together
MAX_DOCUMENT_BYTES = 256_000


class TokenError(Exception):
    """The request may not go on; `str(error)` is safe to log and to send to the client."""


class InvalidToken(TokenError):
    """Not a valid token for whom it was checked (401)."""


class SigningKeysUnavailable(TokenError):
    """The issuer's current keys are not known, so this token cannot be judged now (503)."""


class MissingScope(TokenError):
    """A valid token that does not allow this action (403)."""

    def __init__(self, required: frozenset[str]) -> None:
        super().__init__("The access token does not have the required scope")
        self.required = required


@dataclass(frozen=True, slots=True)
class AccessToken:
    """What a verified token says; `subject` is the person's ID at the issuer. The client and the
    grant are None when it does not name them."""

    subject: str = field(repr=False)  # identifies a person: keep it out of logs
    scopes: frozenset[str]
    issued_at: datetime
    client_id: str | None = None  # the application that the person let in
    grant_id: str | None = field(default=None, repr=False)  # of that one time they let it in
    # Whether an approval has just brought this token: False once refreshed, None if not said.
    is_first: bool | None = None

    def require(self, *scopes: str) -> None:
        """Raise `MissingScope` unless the token has all of `scopes` (name at least one)."""
        if not scopes:
            raise ValueError("Name at least one scope to require")
        required = frozenset(scopes)
        if not required <= self.scopes:
            raise MissingScope(required)


class Discovery(BaseModel):
    """What the issuer says about itself; every address is on its own origin."""

    issuer: str
    jwks_uri: str
    authorization_endpoint: str | None = None
    token_endpoint: str | None = None
    end_session_endpoint: str | None = None

    @property
    def addresses(self) -> list[str]:
        found = (
            self.jwks_uri,
            self.authorization_endpoint,
            self.token_endpoint,
            self.end_session_endpoint,
        )
        return [address for address in found if address is not None]


class _KeySet(BaseModel):
    keys: list[Any]  # read one by one: an odd key must not spoil the others


class UntrustedAnswer(Exception):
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
        self._discovery: Discovery | None = None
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

    async def discovery(self) -> Discovery:
        """The issuer's discovery document, at most `MAX_AGE_SECONDS` old: for sending someone
        there, an issuer that is down is no use, so older ones raise `SigningKeysUnavailable`."""
        if self._is_old():
            await self._refreshed(start=self._may_try())
        if self._discovery is None or self._is_old():
            raise SigningKeysUnavailable("The issuer does not answer right now")
        return self._discovery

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
        return (key_id not in self._keys or self._is_old()) and self._may_try()

    def _is_old(self) -> bool:
        return self._clock() - self._downloaded_at > MAX_AGE_SECONDS

    def _may_try(self) -> bool:
        return self._clock() - self._tried_at >= MIN_INTERVAL_SECONDS

    async def _refresh(self) -> bool:
        self._tried_at = started_at = self._clock()
        try:
            async with asyncio.timeout(DOWNLOAD_TIMEOUT_SECONDS):
                self._discovery, self._keys = await self._download()
        except Exception as error:  # whatever went wrong, the known keys must stay in use
            logger.warning("Signing keys not refreshed: %s", type(error).__name__)
            return False
        self._downloaded_at = started_at
        return True

    async def _download(self) -> tuple[Discovery, dict[str, jwt.PyJWK]]:
        url = f"{self.issuer.rstrip('/')}/.well-known/openid-configuration"
        discovery = Discovery.model_validate_json(await self._get(url))
        if discovery.issuer != self.issuer:
            raise UntrustedAnswer("the discovery document is for another issuer")
        # The issuer's own origin is https (or this machine), so these addresses are too.
        if any(_origin(httpx.URL(address)) != self._origin for address in discovery.addresses):
            raise UntrustedAnswer("an address is not on the issuer's origin")
        key_set = _KeySet.model_validate_json(await self._get(discovery.jwks_uri))
        signing_keys = [key for data in key_set.keys if (key := _signing_key(data))]
        keys = {key.key_id: key for key in signing_keys if isinstance(key.key_id, str)}
        if not keys:
            raise UntrustedAnswer("no key can be used")
        return discovery, keys

    async def _get(self, url: str) -> bytes:
        return await read_document(self._http, self._http.build_request("GET", url))


async def read_document(http: httpx.AsyncClient, request: httpx.Request) -> bytes:
    """The body of the issuer's answer. A redirect or an error status raises `httpx.HTTPStatusError`
    and a body that is too long `UntrustedAnswer`."""
    request.headers["Accept"] = "application/json"
    # Uncompressed, so that a small answer cannot unpack into a huge one.
    request.headers["Accept-Encoding"] = "identity"
    response = await http.send(request, stream=True, follow_redirects=False)
    try:
        response.raise_for_status()  # a redirect is an error too
        return await read_body(response)
    finally:
        await response.aclose()


async def read_body(response: httpx.Response) -> bytes:
    """The body of a streamed answer, or `UntrustedAnswer` when it is too long."""
    body = bytearray()
    async for chunk in response.aiter_raw():
        body += chunk
        if len(body) > MAX_DOCUMENT_BYTES:
            raise UntrustedAnswer("the answer is too large")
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


async def _verified_claims(
    keys: IssuerKeys, token: str, *, audience: str, types: frozenset[str]
) -> dict[str, Any]:
    """The claims of an unexpired token of one of these `typ`s ("" for none), which the issuer of
    `keys` signed for `audience` alone; else `InvalidToken` or `SigningKeysUnavailable`."""
    try:
        if len(token) > MAX_TOKEN_LENGTH:
            raise InvalidToken("Token too long")
        header = jwt.get_unverified_header(token)
        if str(header.get("typ") or "").lower().removeprefix("application/") not in types:
            raise InvalidToken("Not the expected type of token")
        if not (key_id := header.get("kid")):
            raise InvalidToken("Token without a key ID")
        key = await keys.find(key_id)
        if key is None:
            raise InvalidToken("Token signed with an unknown key")
        claims = jwt.decode(
            token,
            key,
            algorithms=[key.algorithm_name],  # the key's own algorithm, not the token's choice
            issuer=keys.issuer,
            audience=audience,
            leeway=CLOCK_SKEW_SECONDS,
            options={
                "require": ["exp", "iat", "iss", "aud", "sub"],
                "enforce_minimum_key_length": True,
            },
        )
    # ValueError: text that is not UTF-8. TypeError: a claim of a type PyJWT did not expect.
    except (jwt.PyJWTError, ValueError, TypeError) as error:
        # The kind of error only: PyJWT's own messages can quote the token.
        raise InvalidToken(f"Token refused: {type(error).__name__}") from None
    # PyJWT accepts a token for several audiences if ours is one of them; we do not.
    if claims["aud"] not in (audience, [audience]):
        raise InvalidToken("Token also issued for someone else")
    if not claims["sub"].strip():
        raise InvalidToken("Token without a subject")
    return claims


async def verified_id_claims(
    keys: IssuerKeys, id_token: str, *, client_id: str, nonce: str
) -> dict[str, Any]:
    """The claims of an ID token issued to this client for the sign-in that sent `nonce` (OpenID
    Connect Core 3.1.3.7); else `InvalidToken` or `SigningKeysUnavailable`."""
    # An access token says `at+jwt`: it must never pass for a sign-in.
    claims = await _verified_claims(
        keys, id_token, audience=client_id, types=frozenset({"", "jwt"})
    )
    if claims.get("azp", client_id) != client_id:
        raise InvalidToken("ID token issued to another client")
    sent = claims.get("nonce")
    # Escaped, because JSON can hold half a character (a lone surrogate), which UTF-8 cannot.
    if not isinstance(sent, str) or not compare_digest(ascii(sent), ascii(nonce)):
        raise InvalidToken("ID token of another sign-in")
    return claims


class TokenVerifier:
    """Accepts only unexpired tokens that the issuer of `keys` signed for `audience` alone."""

    def __init__(self, keys: IssuerKeys, *, audience: str) -> None:
        if not audience.strip():
            raise ValueError("The audience must not be empty")
        self._audience = audience
        self._keys = keys

    async def verify(self, token: str) -> AccessToken:
        """Return what the token says, or raise `InvalidToken` or `SigningKeysUnavailable`."""
        # RFC 9068: the type tells an access token apart from an ID token.
        claims = await _verified_claims(
            self._keys, token, audience=self._audience, types=frozenset({"at+jwt"})
        )
        scope, grant_type = claims.get("scope"), claims.get(GRANT_TYPE_CLAIM)
        try:
            issued_at = datetime.fromtimestamp(claims["iat"], UTC)
        except (ValueError, OverflowError, OSError):
            raise InvalidToken("Token of an impossible time") from None
        return AccessToken(
            subject=claims["sub"],
            scopes=frozenset(scope.split()) if isinstance(scope, str) else frozenset(),
            issued_at=issued_at,
            client_id=_id_in(claims, "client_id", MAX_CLIENT_ID),
            grant_id=_id_in(claims, GRANT_CLAIM, MAX_GRANT_ID),
            is_first=grant_type == FIRST_GRANT_TYPE if isinstance(grant_type, str) else None,
        )


def _id_in(claims: dict[str, Any], name: str, longest: int) -> str | None:
    """The ID in this claim, if it is one that can be stored and shown."""
    value = claims.get(name)
    usable = isinstance(value, str) and 0 < len(value) <= longest and value.isprintable()
    return value if usable else None
