"""Decide whether an access token is a valid Logto token for this API, without asking Logto."""

import logging
import time
from collections.abc import Awaitable, Callable
from typing import Any

import anyio
import httpx2
import jwt
from mcp.server.auth.provider import AccessToken, TokenVerifier

logger = logging.getLogger(__name__)

# Asymmetric only: `none` and the HMAC family can never be valid here.
ALGORITHMS = frozenset({"ES256", "ES384", "ES512", "RS256", "PS256"})
CLOCK_SKEW_SECONDS = 5

type FetchJwks = Callable[[], Awaitable[dict[str, Any]]]


def fetch_from(url: str) -> FetchJwks:
    """Return a function that downloads the key set at `url`."""

    async def fetch() -> dict[str, Any]:
        async with httpx2.AsyncClient(timeout=3) as client:
            response = await client.get(url)
            response.raise_for_status()
            return response.json()

    return fetch


class KeyCache:
    """Logto's public signing keys, kept in memory.

    Keys are downloaded again when they are older than `max_age` or a token names an unknown key,
    at most once every `min_interval` seconds, so forged key names cannot flood Logto. When the
    download fails the known keys stay in use: valid tokens keep working while Logto is down.
    """

    def __init__(
        self,
        fetch: FetchJwks,
        *,
        max_age: float = 300,
        min_interval: float = 10,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._fetch = fetch
        self._max_age = max_age
        self._min_interval = min_interval
        self._clock = clock
        self._keys: dict[str, jwt.PyJWK] = {}
        self._fetched_at = float("-inf")
        self._tried_at = float("-inf")
        self._lock = anyio.Lock()

    async def get(self, key_id: str) -> jwt.PyJWK | None:
        async with self._lock:
            now = self._clock()
            wanted = key_id not in self._keys or now - self._fetched_at > self._max_age
            if wanted and now - self._tried_at >= self._min_interval:
                self._tried_at = now
                await self._refresh(now)
            return self._keys.get(key_id)

    async def _refresh(self, now: float) -> None:
        try:
            key_set = jwt.PyJWKSet.from_dict(await self._fetch())
        except (httpx2.HTTPError, ValueError, jwt.PyJWTError) as error:
            logger.warning("Signing keys not refreshed (%s); keeping the known ones", type(error))
            return
        self._keys = {key.key_id: key for key in key_set.keys if key.key_id}
        self._fetched_at = now


class LogtoTokenVerifier(TokenVerifier):
    """Accept only unexpired access tokens that `issuer` signed for `resource`.

    The scope is checked by the MCP SDK (`required_scopes`), which answers 403 instead of 401.
    """

    def __init__(self, *, issuer: str, resource: str, keys: KeyCache) -> None:
        self._issuer = issuer
        self._resource = resource
        self._keys = keys

    async def verify_token(self, token: str) -> AccessToken | None:
        try:
            claims = await self._claims(token)
        except jwt.PyJWTError as error:
            # The reason only: never the token or its claims.
            logger.info("Token refused: %s", type(error).__name__)
            return None
        return AccessToken(
            token=token,
            client_id=str(claims.get("client_id", "")),
            scopes=str(claims.get("scope", "")).split(),
            expires_at=int(claims["exp"]) + CLOCK_SKEW_SECONDS,
            resource=self._resource,
            subject=claims["sub"],
            claims={"iss": claims["iss"]},
        )

    async def _claims(self, token: str) -> dict[str, Any]:
        header = jwt.get_unverified_header(token)
        if header.get("alg") not in ALGORITHMS:
            raise jwt.InvalidAlgorithmError("unsigned, or signed with a method we do not accept")
        # RFC 9068: tells an access token apart from an ID token.
        if str(header.get("typ", "")).lower().removeprefix("application/") != "at+jwt":
            raise jwt.InvalidTokenError("not an access token")
        key = await self._keys.get(str(header.get("kid", "")))
        if key is None:
            raise jwt.InvalidKeyError("signed with an unknown key")
        claims = jwt.decode(
            token,
            key,
            algorithms=[key.algorithm_name],  # the key's own method, not the token's choice
            issuer=self._issuer,
            audience=self._resource,
            leeway=CLOCK_SKEW_SECONDS,
            options={"require": ["exp", "iat", "iss", "aud", "sub"]},
        )
        # PyJWT accepts a token for several audiences if ours is one of them; we do not.
        if claims["aud"] not in (self._resource, [self._resource]):
            raise jwt.InvalidAudienceError("also issued for another API")
        if not claims["sub"]:
            raise jwt.InvalidTokenError("no subject")
        return claims
