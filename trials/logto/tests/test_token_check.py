"""Token rules, with keys made here: no Logto needed."""

import base64
import json
import time
from typing import Any

import httpx2
import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import ec
from jwt.algorithms import ECAlgorithm

from token_check import KeyCache, LogtoTokenVerifier

ISSUER = "http://localhost:23001/oidc"
RESOURCE = "http://localhost:23003/mcp"

pytestmark = pytest.mark.anyio


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


def jwks(key: ec.EllipticCurvePrivateKey, key_id: str = "key-1") -> dict[str, Any]:
    public = ECAlgorithm.to_jwk(key.public_key(), as_dict=True)
    return {"keys": [{**public, "kid": key_id, "use": "sig"}]}


def sign(
    key: ec.EllipticCurvePrivateKey,
    key_id: str = "key-1",
    typ: str = "at+jwt",
    **changes: Any,
) -> str:
    now = int(time.time())
    claims = {
        "iss": ISSUER,
        "aud": RESOURCE,
        "sub": "user-1",
        "client_id": "client-1",
        "scope": "mcp:whoami",
        "iat": now,
        "exp": now + 3600,
    }
    claims = {name: value for name, value in (claims | changes).items() if value is not None}
    return jwt.encode(claims, key, algorithm="ES384", headers={"kid": key_id, "typ": typ})


class Logto:
    """A stand-in for Logto's key endpoint that counts downloads and can be switched off."""

    def __init__(self, key: ec.EllipticCurvePrivateKey) -> None:
        self.keys = jwks(key)
        self.up = True
        self.downloads = 0
        self.now = 1000.0

    async def fetch(self) -> dict[str, Any]:
        self.downloads += 1
        if not self.up:
            raise httpx2.ConnectError("Logto is stopped")
        return self.keys

    def verifier(self) -> LogtoTokenVerifier:
        cache = KeyCache(self.fetch, clock=lambda: self.now)
        return LogtoTokenVerifier(issuer=ISSUER, resource=RESOURCE, keys=cache)


@pytest.fixture
def key() -> ec.EllipticCurvePrivateKey:
    return ec.generate_private_key(ec.SECP384R1())  # the curve of Logto's default key


@pytest.fixture
def logto(key: ec.EllipticCurvePrivateKey) -> Logto:
    return Logto(key)


async def test_accepts_a_token_for_this_api(logto: Logto, key: ec.EllipticCurvePrivateKey):
    accepted = await logto.verifier().verify_token(sign(key))

    assert accepted is not None
    assert accepted.subject == "user-1"
    assert accepted.scopes == ["mcp:whoami"]


@pytest.mark.parametrize(
    "changes",
    [
        pytest.param({"aud": "https://other.example.com/mcp"}, id="wrong audience"),
        pytest.param({"aud": [RESOURCE, "https://other.example.com"]}, id="shared audience"),
        pytest.param({"aud": f"{RESOURCE}/"}, id="audience with a trailing slash"),
        pytest.param({"aud": None}, id="no audience"),
        pytest.param({"iss": "https://evil.example.com/oidc"}, id="wrong issuer"),
        pytest.param({"iss": None}, id="no issuer"),
        pytest.param({"exp": int(time.time()) - 60}, id="expired"),
        pytest.param({"exp": None}, id="never expires"),
        pytest.param({"nbf": int(time.time()) + 600}, id="not valid yet"),
        pytest.param({"sub": None}, id="no subject"),
        pytest.param({"sub": ""}, id="empty subject"),
        pytest.param({"typ": "JWT"}, id="an ID token"),
    ],
)
async def test_refuses_a_signed_token_with_wrong_claims(
    logto: Logto, key: ec.EllipticCurvePrivateKey, changes: dict[str, Any]
):
    assert await logto.verifier().verify_token(sign(key, **changes)) is None


async def test_refuses_an_unsigned_token(logto: Logto, key: ec.EllipticCurvePrivateKey):
    claims = jwt.decode(sign(key), options={"verify_signature": False})
    headers = {"kid": "key-1", "typ": "at+jwt"}
    unsigned = jwt.encode(claims, key="", algorithm="none", headers=headers)

    assert await logto.verifier().verify_token(unsigned) is None


async def test_refuses_a_tampered_token(logto: Logto, key: ec.EllipticCurvePrivateKey):
    header, payload, signature = sign(key).split(".")
    claims = json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))
    claims["sub"] = "someone-else"
    forged = base64.urlsafe_b64encode(json.dumps(claims).encode()).rstrip(b"=").decode()

    assert await logto.verifier().verify_token(f"{header}.{forged}.{signature}") is None


async def test_refuses_a_token_signed_by_another_key(logto: Logto):
    stranger = ec.generate_private_key(ec.SECP384R1())

    assert await logto.verifier().verify_token(sign(stranger)) is None


async def test_refuses_a_token_signed_with_the_public_key_as_a_password(logto: Logto):
    shared = logto.keys["keys"][0]["x"]
    now = int(time.time())
    claims = {"iss": ISSUER, "aud": RESOURCE, "sub": "user-1", "iat": now, "exp": now + 60}
    headers = {"kid": "key-1", "typ": "at+jwt"}
    forged = jwt.encode(claims, shared, algorithm="HS256", headers=headers)

    assert await logto.verifier().verify_token(forged) is None


@pytest.mark.parametrize("junk", ["", "opaque-token", "a.b.c", "é.é.é"])
async def test_refuses_what_is_not_a_token(logto: Logto, junk: str):
    assert await logto.verifier().verify_token(junk) is None


async def test_keeps_accepting_valid_tokens_while_logto_is_stopped(
    logto: Logto, key: ec.EllipticCurvePrivateKey
):
    verifier = logto.verifier()
    assert await verifier.verify_token(sign(key))
    logto.up = False
    logto.now += 3600  # long past the age at which keys are downloaded again

    assert await verifier.verify_token(sign(key))
    assert logto.downloads == 2


async def test_picks_up_a_new_signing_key(logto: Logto, key: ec.EllipticCurvePrivateKey):
    verifier = logto.verifier()
    assert await verifier.verify_token(sign(key))
    new_key = ec.generate_private_key(ec.SECP384R1())
    logto.keys["keys"] += jwks(new_key, "key-2")["keys"]
    logto.now += 10

    assert await verifier.verify_token(sign(new_key, "key-2"))


async def test_unknown_key_names_do_not_flood_logto(logto: Logto, key: ec.EllipticCurvePrivateKey):
    verifier = logto.verifier()
    for number in range(20):
        assert await verifier.verify_token(sign(key, f"made-up-{number}")) is None

    assert logto.downloads == 1
