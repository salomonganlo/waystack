"""Access token rules, over a fake issuer (`httpx.MockTransport`) and keys made here."""

import asyncio
import base64
import json
import time
from collections.abc import AsyncIterator, Callable, Coroutine
from typing import Any

import httpx
import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import ec, rsa
from jwt.algorithms import ECAlgorithm, RSAAlgorithm

from app.auth.tokens import (
    AccessToken,
    InvalidToken,
    IssuerKeys,
    MissingScope,
    TokenError,
    TokenVerifier,
)

ISSUER = "https://auth.example.com/oidc"
AUDIENCE = "https://api.example.com"
DISCOVERY = f"{ISSUER}/.well-known/openid-configuration"
JWKS = f"{ISSUER}/jwks"
HOUR = 3600

type SigningKey = ec.EllipticCurvePrivateKey | rsa.RSAPrivateKey


def new_key() -> ec.EllipticCurvePrivateKey:
    return ec.generate_private_key(ec.SECP384R1())  # the curve of Logto's default key


def public_jwk(key: SigningKey, key_id: str, **changes: Any) -> dict[str, Any]:
    if isinstance(key, rsa.RSAPrivateKey):
        public = RSAAlgorithm.to_jwk(key.public_key(), as_dict=True)
    else:
        public = ECAlgorithm.to_jwk(key.public_key(), as_dict=True)
    return {**public, "kid": key_id, "use": "sig", **changes}


def sign(
    key: Any,
    *,
    key_id: str | None = "key-1",
    typ: str | None = "at+jwt",
    algorithm: str = "ES384",
    **changes: Any,
) -> str:
    """A valid access token, with `changes` made to its claims (None removes one)."""
    now = int(time.time())
    claims = {
        "iss": ISSUER,
        "aud": AUDIENCE,
        "sub": "user-1",
        "scope": "waystack:read waystack:write",
        "iat": now,
        "exp": now + HOUR,
    } | changes
    claims = {name: value for name, value in claims.items() if value is not None}
    headers = {"typ": typ} | ({"kid": key_id} if key_id is not None else {})
    return jwt.encode(claims, key, algorithm=algorithm, headers=headers)


class Body(httpx.AsyncByteStream):
    """A response body read from the wire, piece by piece."""

    def __init__(self, *pieces: bytes) -> None:
        self.pieces = pieces
        self.sent = 0

    async def __aiter__(self) -> AsyncIterator[bytes]:
        for piece in self.pieces:
            self.sent += 1
            yield piece


def answer(document: object) -> httpx.Response:
    return httpx.Response(200, stream=Body(json.dumps(document).encode()))


class FakeIssuer:
    """Serves a discovery document and a key set; counts the requests and can be down."""

    def __init__(self, *keys: dict[str, Any]) -> None:
        self.discovery: dict[str, Any] = {"issuer": ISSUER, "jwks_uri": JWKS}
        self.keys = list(keys)
        self.up = True
        self.answers: dict[str, httpx.Response] = {}  # URL -> answer, in place of the document
        self.requests: list[str] = []
        self.pause: Callable[[], Coroutine[Any, Any, object]] | None = None
        self.now = 1000.0

    async def __call__(self, request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        self.requests.append(url)
        if self.pause:
            await self.pause()
        if not self.up:
            raise httpx.ConnectError("the issuer is down")
        if url in self.answers:
            return self.answers[url]
        if url == self.discovery.get("jwks_uri"):
            return answer({"keys": self.keys})
        if url.endswith("/.well-known/openid-configuration"):
            return answer(self.discovery)
        return httpx.Response(404)

    @property
    def refreshes(self) -> int:
        return sum(url.endswith("/.well-known/openid-configuration") for url in self.requests)

    def verifier(self, issuer: str = ISSUER) -> TokenVerifier:
        # Even a client that follows redirects must not follow one here.
        http = httpx.AsyncClient(transport=httpx.MockTransport(self), follow_redirects=True)
        keys = IssuerKeys(issuer, http, clock=lambda: self.now)
        return TokenVerifier(issuer=issuer, audience=AUDIENCE, keys=keys)


def verify(verifier: TokenVerifier, token: str) -> AccessToken:
    return asyncio.run(verifier.verify(token))


@pytest.fixture
def key() -> ec.EllipticCurvePrivateKey:
    return new_key()


@pytest.fixture
def issuer(key: ec.EllipticCurvePrivateKey) -> FakeIssuer:
    return FakeIssuer(public_jwk(key, "key-1"))


def test_accepts_a_token_for_this_api(issuer: FakeIssuer, key: SigningKey):
    token = verify(issuer.verifier(), sign(key))

    assert token.subject == "user-1"
    assert token.scopes == {"waystack:read", "waystack:write"}


def test_accepts_a_token_signed_with_rsa():
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    issuer = FakeIssuer(public_jwk(key, "key-1"))

    assert verify(issuer.verifier(), sign(key, algorithm="RS256")).subject == "user-1"


@pytest.mark.parametrize(
    "changes",
    [
        pytest.param({"aud": [AUDIENCE]}, id="our audience in a list"),
        pytest.param({"typ": "application/AT+JWT"}, id="long form of the type"),
    ],
)
def test_accepts_other_spellings_of_a_valid_token(
    issuer: FakeIssuer, key: SigningKey, changes: dict[str, Any]
):
    assert verify(issuer.verifier(), sign(key, **changes)).subject == "user-1"


@pytest.mark.parametrize(
    "changes",
    [
        pytest.param({"aud": "https://other.example.com"}, id="wrong audience"),
        pytest.param({"aud": [AUDIENCE, "https://other.example.com"]}, id="shared audience"),
        pytest.param({"aud": f"{AUDIENCE}/"}, id="audience with a trailing slash"),
        pytest.param({"aud": None}, id="no audience"),
        pytest.param({"iss": "https://evil.example.com/oidc"}, id="wrong issuer"),
        pytest.param({"iss": f"{ISSUER}/"}, id="issuer with a trailing slash"),
        pytest.param({"iss": None}, id="no issuer"),
        pytest.param({"exp": None}, id="never expires"),
        pytest.param({"iat": None}, id="no issue time"),
        pytest.param({"sub": None}, id="no subject"),
        pytest.param({"sub": ""}, id="empty subject"),
        pytest.param({"sub": "  "}, id="blank subject"),
        pytest.param({"typ": "JWT"}, id="an ID token"),
        pytest.param({"typ": None}, id="no type"),
        pytest.param({"key_id": None}, id="no key ID"),
    ],
)
def test_refuses_a_signed_token_that_breaks_a_rule(
    issuer: FakeIssuer, key: SigningKey, changes: dict[str, Any]
):
    with pytest.raises(InvalidToken):
        verify(issuer.verifier(), sign(key, **changes))


@pytest.mark.parametrize(
    ("claim", "offset"), [("exp", -3), ("nbf", 3), ("iat", 3)], ids=["exp", "nbf", "iat"]
)
def test_allows_clocks_to_differ_by_a_few_seconds(
    issuer: FakeIssuer, key: SigningKey, claim: str, offset: int
):
    changes: dict[str, Any] = {claim: int(time.time()) + offset}

    assert verify(issuer.verifier(), sign(key, **changes)).subject == "user-1"


@pytest.mark.parametrize(
    ("claim", "offset"), [("exp", -10), ("nbf", 60), ("iat", 60)], ids=["exp", "nbf", "iat"]
)
def test_refuses_a_token_used_outside_its_lifetime(
    issuer: FakeIssuer, key: SigningKey, claim: str, offset: int
):
    changes: dict[str, Any] = {claim: int(time.time()) + offset}

    with pytest.raises(InvalidToken):
        verify(issuer.verifier(), sign(key, **changes))


def test_refuses_an_unsigned_token(issuer: FakeIssuer):
    with pytest.raises(InvalidToken):
        verify(issuer.verifier(), sign(None, algorithm="none"))


def test_refuses_a_token_signed_with_the_public_key_as_a_password(issuer: FakeIssuer):
    with pytest.raises(InvalidToken):
        verify(issuer.verifier(), sign(issuer.keys[0]["x"], algorithm="HS256"))


def test_ignores_a_shared_secret_published_as_a_key(key: SigningKey):
    secret = "test-key" * 4
    encoded = base64.urlsafe_b64encode(secret.encode()).rstrip(b"=").decode()
    shared = {"kty": "oct", "k": encoded, "alg": "HS256", "kid": "shared"}
    issuer = FakeIssuer(public_jwk(key, "key-1"), shared)

    with pytest.raises(InvalidToken):
        verify(issuer.verifier(), sign(secret, key_id="shared", algorithm="HS256"))


def test_ignores_a_key_published_for_encryption(key: SigningKey):
    issuer = FakeIssuer(public_jwk(new_key(), "other"), public_jwk(key, "key-1", use="enc"))

    with pytest.raises(InvalidToken):
        verify(issuer.verifier(), sign(key))


def test_uses_the_algorithm_of_the_key_and_not_the_one_the_token_names():
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    issuer = FakeIssuer(public_jwk(key, "key-1", alg="RS256"))

    with pytest.raises(InvalidToken):
        verify(issuer.verifier(), sign(key, algorithm="PS256"))


def test_refuses_a_token_signed_by_another_key(issuer: FakeIssuer):
    with pytest.raises(InvalidToken):
        verify(issuer.verifier(), sign(new_key()))


def test_refuses_a_tampered_token(issuer: FakeIssuer, key: SigningKey):
    header, _, signature = sign(key).split(".")
    _, payload, _ = sign(key, sub="someone-else").split(".")

    with pytest.raises(InvalidToken):
        verify(issuer.verifier(), f"{header}.{payload}.{signature}")


@pytest.mark.parametrize("junk", ["", "opaque-token", "a.b.c", "é.é.é", "\ud800.a.b"])
def test_refuses_what_is_not_a_token(issuer: FakeIssuer, junk: str):
    with pytest.raises(InvalidToken):
        verify(issuer.verifier(), junk)


@pytest.mark.parametrize("scope", [None, "", 7, ["waystack:read"]])
def test_a_token_without_a_scope_text_has_no_scopes(
    issuer: FakeIssuer, key: SigningKey, scope: object
):
    assert verify(issuer.verifier(), sign(key, scope=scope)).scopes == frozenset()


def test_a_missing_scope_is_not_a_bad_token(issuer: FakeIssuer, key: SigningKey):
    token = verify(issuer.verifier(), sign(key, scope="waystack:read"))

    token.require("waystack:read")
    with pytest.raises(MissingScope) as missing:
        token.require("waystack:read", "waystack:write")

    assert missing.value.required == {"waystack:read", "waystack:write"}
    assert not isinstance(missing.value, InvalidToken)
    assert isinstance(missing.value, TokenError)


@pytest.mark.parametrize(
    "changes",
    [
        {"exp": 1},
        {"aud": "private-audience"},
        {"iss": "private-issuer"},
        {"typ": "private-type"},
        {"key_id": "private-key-id"},
        {"nbf": "private-time"},
    ],
    ids=lambda changes: next(iter(changes)),
)
def test_errors_and_logs_never_repeat_the_token(
    issuer: FakeIssuer,
    key: SigningKey,
    changes: dict[str, Any],
    caplog: pytest.LogCaptureFixture,
):
    caplog.set_level("DEBUG", logger="app")
    token = sign(key, sub="private-person", **changes)

    with pytest.raises(InvalidToken) as refused:
        verify(issuer.verifier(), token)

    said = f"{refused.value!r} {caplog.text}"
    assert "private" not in said
    assert not any(part in said for part in token.split("."))
    assert refused.value.__cause__ is None
    assert refused.value.__suppress_context__ or refused.value.__context__ is None


def test_printing_an_accepted_token_does_not_name_the_person(issuer: FakeIssuer, key: SigningKey):
    assert "user-1" not in repr(verify(issuer.verifier(), sign(key)))
