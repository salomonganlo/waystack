"""Check an access token without asking the issuer: who issued it, for whom, until when.

    keys = IssuerKeys(issuer, http)  # one per issuer, for the life of the app
    verifier = TokenVerifier(issuer=issuer, audience=api_url, keys=keys)

    token = await verifier.verify(bearer)  # InvalidToken -> 401
    token.require("waystack:write")  # MissingScope -> 403

No error message or log line here repeats a token or its claims.
"""

import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

import httpx
import jwt
from pydantic import BaseModel

# Public-key signatures only: `none` and the shared-secret HMAC family are never valid here.
ALGORITHMS = frozenset({"ES256", "ES384", "ES512", "RS256", "PS256"})
CLOCK_SKEW_SECONDS = 5


class TokenError(Exception):
    """The request may not go on; `str(error)` is safe to log and to send to the client."""


class InvalidToken(TokenError):
    """Not a valid access token for this API (401)."""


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
        """Raise `MissingScope` unless the token has all of `scopes`."""
        required = frozenset(scopes)
        if not required <= self.scopes:
            raise MissingScope(required)


class _Discovery(BaseModel):
    issuer: str
    jwks_uri: str


class _KeySet(BaseModel):
    keys: list[dict[str, Any]]


class IssuerKeys:
    """The issuer's public signing keys."""

    def __init__(
        self,
        issuer: str,
        http: httpx.AsyncClient,
        *,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._discovery_url = f"{issuer.rstrip('/')}/.well-known/openid-configuration"
        self._http = http
        self._clock = clock
        self._keys: dict[str, jwt.PyJWK] = {}

    async def find(self, key_id: str) -> jwt.PyJWK | None:
        """Return the key with that ID, or None when the issuer does not publish it."""
        if not self._keys:
            self._keys = await self._download()
        return self._keys.get(key_id)

    async def _download(self) -> dict[str, jwt.PyJWK]:
        discovery = _Discovery.model_validate_json(await self._get(self._discovery_url))
        key_set = _KeySet.model_validate_json(await self._get(discovery.jwks_uri))
        return {
            key.key_id: key
            for key in jwt.PyJWKSet(key_set.keys).keys
            if isinstance(key.key_id, str)
            and key.algorithm_name in ALGORITHMS
            and key.public_key_use in (None, "sig")
        }

    async def _get(self, url: str) -> bytes:
        response = await self._http.get(url)
        return response.raise_for_status().content


class TokenVerifier:
    """Accepts only unexpired access tokens that `issuer` signed for `audience` alone."""

    def __init__(self, *, issuer: str, audience: str, keys: IssuerKeys) -> None:
        self._issuer = issuer
        self._audience = audience
        self._keys = keys

    async def verify(self, token: str) -> AccessToken:
        """Return what the token says, or raise `InvalidToken`."""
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
        header = jwt.get_unverified_header(token)
        # RFC 9068: tells an access token apart from an ID token.
        if str(header.get("typ")).lower().removeprefix("application/") != "at+jwt":
            raise InvalidToken("Not an access token")
        key = await self._keys.find(header.get("kid", ""))
        if key is None:
            raise InvalidToken("Access token signed with an unknown key")
        claims = jwt.decode(
            token,
            key,
            algorithms=[key.algorithm_name],  # the key's own algorithm, not the token's choice
            issuer=self._issuer,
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
