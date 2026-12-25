"""Access token rules, over a fake issuer (`httpx.MockTransport`) and keys made here."""

import asyncio
import base64
import gzip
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
    SigningKeysUnavailable,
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
    crit: str | None = None,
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
    headers: dict[str, Any] = {"typ": typ}
    if key_id is not None:
        headers["kid"] = key_id
    if crit is not None:
        headers |= {"crit": [crit], crit: True}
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
        self.keys: list[Any] = list(keys)
        self.up = True
        self.answers: dict[str, httpx.Response] = {}  # URL -> answer, in place of the document
        self.requests: list[str] = []
        self.accepted_encodings: list[str] = []
        self.pause: Callable[[], Coroutine[Any, Any, object]] | None = None
        self.now = 1000.0

    async def __call__(self, request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        self.requests.append(url)
        self.accepted_encodings.append(request.headers["Accept-Encoding"])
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

    def issuer_keys(self, issuer: str = ISSUER) -> IssuerKeys:
        # Even a client that follows redirects must not follow one here.
        http = httpx.AsyncClient(transport=httpx.MockTransport(self), follow_redirects=True)
        return IssuerKeys(issuer, http, clock=lambda: self.now)

    def verifier(self, issuer: str = ISSUER) -> TokenVerifier:
        return TokenVerifier(self.issuer_keys(issuer), audience=AUDIENCE)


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


def test_the_discovery_document_is_current_or_none_at_all(issuer: FakeIssuer):
    """Someone is sent to these addresses: those of an issuer that is down are no use."""
    issuer.discovery["token_endpoint"] = f"{ISSUER}/token"
    keys = issuer.issuer_keys()

    async def token_endpoint() -> str | None:
        return (await keys.discovery()).token_endpoint

    async def check() -> None:
        assert await token_endpoint() == f"{ISSUER}/token"
        issuer.up = False
        issuer.now += 200
        assert await token_endpoint() == f"{ISSUER}/token"
        assert issuer.refreshes == 1
        issuer.now += 200
        for _ in range(3):  # one download is tried, not three
            with pytest.raises(SigningKeysUnavailable):
                await keys.discovery()
        assert issuer.refreshes == 2
        assert await keys.find("key-1")  # tokens can still be checked
        issuer.up = True
        issuer.now += 10
        assert await token_endpoint() == f"{ISSUER}/token"

    asyncio.run(check())


@pytest.mark.parametrize(
    "name", ["authorization_endpoint", "token_endpoint", "end_session_endpoint"]
)
@pytest.mark.parametrize("address", ["https://evil.example.com/x", "http://auth.example.com/x"])
def test_an_address_on_another_origin_spoils_the_document(
    issuer: FakeIssuer, name: str, address: str
):
    issuer.discovery[name] = address

    with pytest.raises(SigningKeysUnavailable):
        asyncio.run(issuer.issuer_keys().discovery())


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


def test_refuses_a_token_signed_with_a_weak_key():
    key = rsa.generate_private_key(public_exponent=65537, key_size=1024)
    issuer = FakeIssuer(public_jwk(key, "key-1"))

    with pytest.warns(jwt.InsecureKeyLengthWarning):
        token = sign(key, algorithm="RS256")
    with pytest.raises(InvalidToken):
        verify(issuer.verifier(), token)


@pytest.mark.parametrize(("length", "accepted"), [(16_384, True), (16_385, False)])
def test_refuses_a_very_long_token_before_reading_it(
    issuer: FakeIssuer, key: SigningKey, length: int, accepted: bool
):
    # Three bytes of a claim are four characters of the token; the signature may pad the rest.
    token = next(
        token
        for size in range(11_500, 12_300)
        if len(token := sign(key, scope="s" * size)) == length
    )

    if accepted:
        assert verify(issuer.verifier(), token).subject == "user-1"
    else:
        with pytest.raises(InvalidToken):
            verify(issuer.verifier(), token)
        assert issuer.requests == []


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
    with pytest.raises(ValueError, match="scope"):
        token.require()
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
        {"crit": "private-extension"},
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


# Finding the keys


@pytest.mark.parametrize(
    "url",
    [
        pytest.param("http://auth.example.com/oidc", id="http"),
        pytest.param("http://localhost.example.com/oidc", id="http, looks like localhost"),
        pytest.param("ftp://localhost/oidc", id="another scheme"),
        pytest.param("auth.example.com/oidc", id="no scheme"),
        pytest.param("https:///oidc", id="no host"),
        pytest.param("https://auth.example.com/oidc?tenant=1", id="query"),
        pytest.param("", id="empty"),
        pytest.param(" ", id="blank"),
    ],
)
def test_an_unsafe_issuer_address_is_refused_at_startup(url: str):
    with pytest.raises(ValueError, match="issuer"):
        IssuerKeys(url, httpx.AsyncClient())


@pytest.mark.parametrize("audience", ["", " "])
def test_an_empty_audience_is_refused_at_startup(issuer: FakeIssuer, audience: str):
    with pytest.raises(ValueError, match="audience"):
        TokenVerifier(issuer.issuer_keys(), audience=audience)


@pytest.mark.parametrize("host", ["localhost:3001", "127.0.0.1:3001", "[::1]:3001"])
def test_http_is_allowed_on_this_machine(key: SigningKey, host: str):
    url = f"http://{host}/oidc"
    issuer = FakeIssuer(public_jwk(key, "key-1"))
    issuer.discovery = {"issuer": url, "jwks_uri": f"{url}/jwks"}

    assert verify(issuer.verifier(url), sign(key, iss=url)).subject == "user-1"


@pytest.mark.parametrize(
    "changes",
    [
        pytest.param({"issuer": "https://evil.example.com/oidc"}, id="another issuer"),
        pytest.param({"issuer": f"{ISSUER}/"}, id="issuer with a trailing slash"),
        pytest.param({"issuer": None}, id="no issuer"),
        pytest.param({"jwks_uri": None}, id="no key address"),
        pytest.param({"jwks_uri": "http://auth.example.com/oidc/jwks"}, id="keys over http"),
        pytest.param({"jwks_uri": "https://evil.example.com/jwks"}, id="keys on another host"),
        pytest.param({"jwks_uri": "https://auth.example.com:8443/jwks"}, id="keys on another port"),
        pytest.param({"jwks_uri": "https://[broken/jwks"}, id="broken key address"),
    ],
)
def test_does_not_trust_a_wrong_discovery_document(
    issuer: FakeIssuer, key: SigningKey, changes: dict[str, Any]
):
    issuer.discovery |= changes

    with pytest.raises(SigningKeysUnavailable):
        verify(issuer.verifier(), sign(key))

    assert issuer.requests == [DISCOVERY]


@pytest.mark.parametrize("url", [DISCOVERY, JWKS])
@pytest.mark.parametrize(
    "location", ["https://evil.example.com/jwks", "https://auth.example.com/elsewhere"]
)
def test_never_follows_a_redirect(issuer: FakeIssuer, key: SigningKey, url: str, location: str):
    issuer.answers[url] = httpx.Response(302, headers={"Location": location})

    with pytest.raises(SigningKeysUnavailable):
        verify(issuer.verifier(), sign(key))

    assert location not in issuer.requests


@pytest.mark.parametrize("url", [DISCOVERY, JWKS])
def test_stops_reading_an_answer_that_is_too_large(issuer: FakeIssuer, key: SigningKey, url: str):
    body = Body(*[b" " * 65_536] * 100)
    issuer.answers[url] = httpx.Response(200, stream=body)

    with pytest.raises(SigningKeysUnavailable):
        verify(issuer.verifier(), sign(key))

    assert body.sent < 10


@pytest.mark.parametrize(
    "document",
    [
        pytest.param([], id="not an object"),
        pytest.param({}, id="no keys field"),
        pytest.param({"keys": []}, id="no keys"),
        pytest.param({"keys": [{"kty": "EC", "kid": "key-1"}]}, id="unusable key"),
    ],
)
def test_a_key_set_without_a_usable_key_never_replaces_the_known_keys(
    issuer: FakeIssuer, key: SigningKey, document: object
):
    verifier = issuer.verifier()
    verify(verifier, sign(key))
    issuer.answers[JWKS] = answer(document)
    issuer.now += HOUR

    assert verify(verifier, sign(key)).subject == "user-1"


def test_a_key_set_for_encryption_only_never_replaces_the_known_keys(
    issuer: FakeIssuer, key: SigningKey
):
    verifier = issuer.verifier()
    verify(verifier, sign(key))
    issuer.keys = [public_jwk(new_key(), "key-1", use="enc")]
    issuer.now += HOUR

    assert verify(verifier, sign(key)).subject == "user-1"


def test_gives_up_on_an_issuer_that_does_not_answer(
    issuer: FakeIssuer, key: SigningKey, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setattr("app.auth.tokens.DOWNLOAD_TIMEOUT_SECONDS", 0.01)
    issuer.pause = lambda: asyncio.sleep(2)

    with pytest.raises(SigningKeysUnavailable):
        verify(issuer.verifier(), sign(key))


def test_keys_are_requested_uncompressed(issuer: FakeIssuer, key: SigningKey):
    verify(issuer.verifier(), sign(key))

    assert issuer.accepted_encodings == ["identity", "identity"]


def test_never_unpacks_a_compressed_answer(issuer: FakeIssuer, key: SigningKey):
    packed = gzip.compress(json.dumps({"keys": issuer.keys}).encode())
    headers = {"Content-Encoding": "gzip"}
    issuer.answers[JWKS] = httpx.Response(200, headers=headers, stream=Body(packed))

    with pytest.raises(SigningKeysUnavailable):
        verify(issuer.verifier(), sign(key))


@pytest.mark.parametrize(("size", "accepted"), [(256_000, True), (256_001, False)])
def test_the_size_limit_of_an_answer(
    issuer: FakeIssuer, key: SigningKey, size: int, accepted: bool
):
    document = json.dumps({"keys": issuer.keys}).encode().ljust(size)
    issuer.answers[JWKS] = httpx.Response(200, stream=Body(document))

    if accepted:
        assert verify(issuer.verifier(), sign(key)).subject == "user-1"
    else:
        with pytest.raises(SigningKeysUnavailable):
            verify(issuer.verifier(), sign(key))


@pytest.mark.parametrize(
    "odd",
    [
        pytest.param({"alg": "none"}, id="no algorithm"),
        pytest.param({"alg": ["ES384"]}, id="algorithms in a list"),
        pytest.param({"alg": "made-up"}, id="unknown algorithm"),
        pytest.param({"kid": ["key-2"]}, id="key ID in a list"),
        pytest.param({"kty": 7}, id="key type is a number"),
        pytest.param({"x": 7}, id="coordinate is a number"),
        pytest.param({"crv": None}, id="no curve"),
        pytest.param(None, id="not an object"),
    ],
)
def test_one_odd_key_does_not_spoil_the_others(key: SigningKey, odd: dict[str, Any] | None):
    spoiled = None if odd is None else public_jwk(new_key(), "key-2") | odd
    issuer = FakeIssuer(public_jwk(key, "key-1"))
    issuer.keys = [spoiled, *issuer.keys, spoiled]

    assert verify(issuer.verifier(), sign(key)).subject == "user-1"


# Keeping the keys


def test_keys_are_downloaded_once_for_many_tokens(issuer: FakeIssuer, key: SigningKey):
    verifier = issuer.verifier()
    for _ in range(5):
        verify(verifier, sign(key))
        issuer.now += 50

    assert issuer.requests == [DISCOVERY, JWKS]


def test_a_withdrawn_key_stops_working_after_five_minutes(issuer: FakeIssuer, key: SigningKey):
    verifier = issuer.verifier()
    verify(verifier, sign(key))
    issuer.keys = [public_jwk(new_key(), "key-2")]
    issuer.now += 301

    with pytest.raises(InvalidToken):
        verify(verifier, sign(key))


def test_a_new_key_is_picked_up_at_once(issuer: FakeIssuer, key: SigningKey):
    verifier = issuer.verifier()
    verify(verifier, sign(key))
    added = new_key()
    issuer.keys.append(public_jwk(added, "key-2"))
    issuer.now += 11

    assert verify(verifier, sign(added, key_id="key-2")).subject == "user-1"


def test_random_key_ids_cannot_flood_the_issuer(issuer: FakeIssuer, key: SigningKey):
    verifier = issuer.verifier()
    refusals: list[type[TokenError]] = []
    for number in range(20):  # one second apart
        with pytest.raises(TokenError) as refused:
            verify(verifier, sign(key, key_id=f"made-up-{number}"))
        refusals.append(refused.type)
        verify(verifier, sign(key))  # a good token is not affected
        issuer.now += 1

    assert issuer.refreshes == 2
    # Refused for good only by a key set downloaded for it; in between, nobody can tell.
    not_known = [SigningKeysUnavailable] * 9
    assert refusals == [InvalidToken, *not_known, InvalidToken, *not_known]


def test_an_unknown_key_is_not_judged_by_an_old_key_set(issuer: FakeIssuer, key: SigningKey):
    verifier = issuer.verifier()
    verify(verifier, sign(key))
    issuer.up = False
    issuer.now += 11

    with pytest.raises(SigningKeysUnavailable):
        verify(verifier, sign(new_key(), key_id="key-2"))
    assert verify(verifier, sign(key)).subject == "user-1"


def test_a_token_without_a_key_id_never_causes_a_download(issuer: FakeIssuer, key: SigningKey):
    with pytest.raises(InvalidToken):
        verify(issuer.verifier(), sign(key, key_id=None))

    assert issuer.requests == []


def test_failed_downloads_cannot_flood_the_issuer(issuer: FakeIssuer, key: SigningKey):
    issuer.up = False
    verifier = issuer.verifier()
    for _ in range(20):
        with pytest.raises(SigningKeysUnavailable):
            verify(verifier, sign(key))
        issuer.now += 1

    assert issuer.refreshes == 2


def test_known_keys_work_for_a_day_while_the_issuer_is_down(
    issuer: FakeIssuer, key: SigningKey, caplog: pytest.LogCaptureFixture
):
    verifier = issuer.verifier()
    verify(verifier, sign(key))
    issuer.up = False

    issuer.now += 24 * HOUR - 1
    assert verify(verifier, sign(key)).subject == "user-1"
    assert "ConnectError" in caplog.text

    issuer.now += 2
    with pytest.raises(SigningKeysUnavailable) as unavailable:
        verify(verifier, sign(key))
    assert not isinstance(unavailable.value, InvalidToken)

    issuer.up = True
    issuer.now += 11
    assert verify(verifier, sign(key)).subject == "user-1"


def test_simultaneous_requests_share_one_download(issuer: FakeIssuer, key: SigningKey):
    issuer.pause = lambda: asyncio.sleep(0.01)
    verifier = issuer.verifier()

    async def at_once() -> list[AccessToken]:
        return await asyncio.gather(*(verifier.verify(sign(key)) for _ in range(10)))

    assert len(asyncio.run(at_once())) == 10
    assert issuer.requests == [DISCOVERY, JWKS]


def test_a_slow_refresh_does_not_hold_up_tokens_with_a_known_key(
    issuer: FakeIssuer, key: SigningKey
):
    verifier = issuer.verifier()

    async def verify_during_a_refresh() -> AccessToken:
        await verifier.verify(sign(key))
        issuer.now += 301
        issuer.pause = gate = Gate()
        refreshing = asyncio.create_task(verifier.verify(sign(key)))
        await until_reached(gate)
        try:
            return await asyncio.wait_for(verifier.verify(sign(key)), timeout=1)
        finally:
            gate.open.set()
            await refreshing

    assert asyncio.run(verify_during_a_refresh()).subject == "user-1"
    assert issuer.refreshes == 2


class Gate:
    """Holds the issuer's answers back until `open` is set."""

    def __init__(self) -> None:
        self.reached = asyncio.Event()
        self.open = asyncio.Event()

    async def __call__(self) -> None:
        self.reached.set()
        await self.open.wait()


async def until_reached(gate: Gate) -> None:
    await asyncio.wait_for(gate.reached.wait(), timeout=1)


def test_a_client_that_disconnects_does_not_stop_the_download(issuer: FakeIssuer, key: SigningKey):
    verifier = issuer.verifier()

    async def disconnect_then_retry() -> AccessToken:
        issuer.pause = gate = Gate()
        gone = asyncio.create_task(verifier.verify(sign(key)))
        await until_reached(gate)
        gone.cancel()
        with pytest.raises(asyncio.CancelledError):
            await gone
        waiting = asyncio.create_task(verifier.verify(sign(key)))
        await asyncio.sleep(0)
        gate.open.set()
        return await asyncio.wait_for(waiting, timeout=1)

    assert asyncio.run(disconnect_then_retry()).subject == "user-1"
    assert issuer.requests == [DISCOVERY, JWKS]


def test_closing_stops_a_running_download(issuer: FakeIssuer):
    keys = issuer.issuer_keys()

    async def close_during_a_download() -> None:
        issuer.pause = gate = Gate()
        waiting = asyncio.create_task(keys.find("key-1"))
        await until_reached(gate)

        await asyncio.wait_for(keys.aclose(), timeout=1)

        with pytest.raises(SigningKeysUnavailable):
            await asyncio.wait_for(waiting, timeout=1)
        assert asyncio.all_tasks() == {asyncio.current_task()}

    asyncio.run(close_during_a_download())


def test_closing_without_a_download_does_nothing(issuer: FakeIssuer):
    asyncio.run(issuer.issuer_keys().aclose())


def test_an_unexpected_error_in_a_download_is_logged_and_contained(
    issuer: FakeIssuer, key: SigningKey, caplog: pytest.LogCaptureFixture
):
    async def fail() -> None:
        raise RuntimeError("a bug")

    issuer.pause = fail

    with pytest.raises(SigningKeysUnavailable):
        verify(issuer.verifier(), sign(key))
    assert "RuntimeError" in caplog.text
