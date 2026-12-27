"""The hosted site in tests: an invented sign-in service that signs real tokens, and a browser
that signs in through it. Nothing here reaches the network."""

import base64
import hashlib
import json
import secrets
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, cast
from unittest.mock import patch
from urllib.parse import parse_qs, unquote_plus, urlsplit

import httpx
import httpx2
from cryptography.hazmat.primitives.asymmetric import ec
from fastapi import FastAPI
from jwt.api_jws import PyJWS
from pydantic import SecretStr

from app.auth.sign_in import SignIn
from app.auth.tokens import IssuerKeys
from app.config import Settings
from app.main import create_app
from app.web import get_sign_in
from app.website import WEBSITE_BUILD
from tests.conftest import CsrfTestClient, isolated_settings
from tests.unit.test_tokens import new_key, public_jwk

SITE_NAME = "waystack.example.com"
SITE = f"https://{SITE_NAME}"
ISSUER = "https://auth.example.com/oidc"
CLIENT_ID = "waystack-web"
CLIENT_SECRET = "test-secret:/+"  # with characters that Basic must encode
APP_ID = "waystack-server"  # the machine-to-machine application
APP_SECRET = "test-app-secret:/+"

API_TOKEN = "test-api-token"

ADA: Mapping[str, Any] = {
    "sub": "ada",
    "name": "Ada Example",
    "email": "ada@example.com",
    "email_verified": True,
}


def query_of(address: str) -> dict[str, str]:
    return {name: values[0] for name, values in parse_qs(urlsplit(address).query).items()}


@dataclass
class Grant:
    """What a code stands for."""

    request: Mapping[str, str]
    claims: Mapping[str, Any]


@dataclass
class FakeSignInService:
    """An OpenID Connect provider: `httpx.MockTransport` asks it what the app asks, and
    `authorize` stands for the pages a person sees there. Attributes make it misbehave."""

    issuer: str = ISSUER
    site: str = SITE
    up: bool = True
    token_status: int = 200
    token_body: bytes | None = None  # in place of the real answer
    id_token_claims: dict[str, Any] = field(default_factory=dict[str, Any])  # None removes one
    id_token: str | None = None  # in place of a signed one
    header: dict[str, Any] = field(default_factory=dict[str, Any])
    signing_key: ec.EllipticCurvePrivateKey = field(default_factory=new_key)
    key_id: str = "key-1"
    grants: dict[str, Grant] = field(default_factory=dict[str, Grant])
    requests: list[str] = field(default_factory=list[str])
    asked_again: bool = True  # someone sent to prove who they are has to do so
    users: set[str] = field(default_factory=set[str])  # who can be deleted there
    # Whom they let in there: the client and the time (`iat`) of each grant, by its ID.
    assistant_grants: dict[str, dict[str, tuple[str, int]]] = field(
        default_factory=dict[str, dict[str, tuple[str, int]]]
    )
    api_status: int | None = None  # what the Management API answers instead
    api_body: bytes = b""
    while_deleting: Callable[[], object] = lambda: None

    def __post_init__(self) -> None:
        self.published = [public_jwk(self.signing_key, self.key_id)]
        self.now = 1000.0  # the clock of the key cache

    def service(self) -> SignIn:
        """The app's own client of this service."""
        http = httpx.AsyncClient(transport=httpx.MockTransport(self.answer))
        return SignIn(
            IssuerKeys(self.issuer, http, clock=lambda: self.now),
            http,
            client_id=CLIENT_ID,
            client_secret=CLIENT_SECRET,
            public_url=self.site,
        )

    def authorize(self, address: str, claims: Mapping[str, Any] = ADA) -> str:
        """Someone signs in at the address the app sent them to; where they are sent back."""
        sent = query_of(address)
        assert address.startswith(f"{self.issuer}/auth?")
        assert sent["response_type"] == "code"
        assert sent["client_id"] == CLIENT_ID
        assert sent["redirect_uri"] == f"{self.site}/auth/callback"
        assert sent["code_challenge_method"] == "S256"
        assert {"openid", "email"} <= set(sent["scope"].split())
        if "max_age" in sent and self.asked_again:
            claims = {**claims, "auth_time": int(time.time())}
        if isinstance(claims.get("sub"), str):
            self.users.add(claims["sub"])
        code = secrets.token_urlsafe(16)
        self.grants[code] = Grant(sent, claims)
        back = {"code": code, "state": sent["state"], "iss": self.issuer}
        return str(httpx.URL(sent["redirect_uri"], params=back))

    def answer(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request.url.path)
        return self.answer_the_app(request)

    def answer_the_app(self, request: httpx.Request) -> httpx.Response:
        """The same for what the app asks by itself, in the background too: `requests` holds
        only what someone's sign-in asks."""
        if not self.up:
            raise httpx.ConnectError("the sign-in service is down")
        if request.url.path.startswith("/api/"):
            return self._management_api(request)
        match request.url.path.removeprefix(urlsplit(self.issuer).path):
            case "/.well-known/openid-configuration":
                return _json(self.discovery())
            case "/jwks":
                return _json({"keys": self.published})
            case "/token":
                return self._token(request)
            case _:
                return httpx.Response(404)

    def discovery(self) -> dict[str, str]:
        return {
            "issuer": self.issuer,
            "jwks_uri": f"{self.issuer}/jwks",
            "authorization_endpoint": f"{self.issuer}/auth",
            "token_endpoint": f"{self.issuer}/token",
            "end_session_endpoint": f"{self.issuer}/session/end",
        }

    def _token(self, request: httpx.Request) -> httpx.Response:
        if self.token_status != 200 or self.token_body is not None:
            return httpx.Response(self.token_status, stream=_Body(self.token_body or b"{}"))
        encoded = request.headers["authorization"].removeprefix("Basic ")
        client_id, _, secret = base64.b64decode(encoded).decode().partition(":")
        form = query_of(f"?{request.content.decode()}")
        for_app = form["grant_type"] == "client_credentials"
        known = (APP_ID, APP_SECRET) if for_app else (CLIENT_ID, CLIENT_SECRET)
        if (unquote_plus(client_id), unquote_plus(secret)) != known:
            return _json({"error": "invalid_client"}, 401)
        if for_app:
            assert form["resource"] == "https://default.logto.app/api"
            assert {"delete:users", "update:users"} & set(form["scope"].split())
            return _json(
                {
                    "access_token": API_TOKEN,
                    "token_type": "Bearer",
                    "expires_in": 3600,
                    "scope": "all",
                }
            )
        grant = self.grants.pop(form["code"], None)  # a code works once
        digest = hashlib.sha256(form["code_verifier"].encode()).digest()
        challenge = base64.urlsafe_b64encode(digest).rstrip(b"=").decode()
        if (
            grant is None
            or form["grant_type"] != "authorization_code"
            or form["redirect_uri"] != grant.request["redirect_uri"]
            or challenge != grant.request["code_challenge"]
        ):
            return _json({"error": "invalid_grant"}, 400)
        return _json(
            {
                "access_token": "test-access-token",
                "token_type": "Bearer",
                "expires_in": 3600,
                "id_token": self.id_token or self.sign(grant),
            }
        )

    def _management_api(self, request: httpx.Request) -> httpx.Response:
        """`DELETE /api/users/{id}`, and that person's grants, as Logto 1.47.0 answers them."""
        assert request.headers["authorization"] == f"Bearer {API_TOKEN}"
        self.while_deleting()
        if self.api_status is not None:
            return httpx.Response(self.api_status, stream=_Body(self.api_body))
        subject, _, of_grants = request.url.path.removeprefix("/api/users/").partition("/grants")
        if request.url.path.endswith("/grants") or of_grants:
            return self._grants(request.method, subject, of_grants.removeprefix("/"))
        assert request.method == "DELETE"
        if subject not in self.users:
            return _json({"code": "entity.not_found", "message": "Not found"}, 404)
        self.users.remove(subject)
        return httpx.Response(204, stream=_Body(b""))

    def _grants(self, method: str, subject: str, grant_id: str) -> httpx.Response:
        grants = self.assistant_grants.get(subject, {})
        if method == "GET":
            listed = [
                {
                    "id": known,
                    "payload": {"kind": "Grant", "clientId": client, "iat": at, "exp": at + 9999},
                    "expiresAt": (at + 9999) * 1000,
                    "application": {"id": client, "name": "An assistant"},
                }
                for known, (client, at) in grants.items()
            ]
            return _json({"grants": listed})
        assert method == "DELETE"
        if grants.pop(grant_id, None) is None:
            return _json({"code": "oidc.invalid_grant", "message": "Not found"}, 404)
        return httpx.Response(204, stream=_Body(b""))

    def sign(self, grant: Grant) -> str:
        now = int(time.time())
        claims = {
            "iss": self.issuer,
            "aud": CLIENT_ID,
            "iat": now,
            "exp": now + 3600,
            "nonce": grant.request["nonce"],
            **grant.claims,
            **self.id_token_claims,
        }
        given = {name: value for name, value in claims.items() if value is not None}
        # `jwt.encode` would refuse to sign a claim of the wrong type.
        return PyJWS().encode(
            json.dumps(given).encode(),
            self.signing_key,
            algorithm="ES384",
            headers={"kid": self.key_id, **self.header},
        )


class _Body(httpx.AsyncByteStream):
    def __init__(self, content: bytes) -> None:
        self._content = content

    async def __aiter__(self):
        yield self._content


def _json(document: object, status: int = 200) -> httpx.Response:
    return httpx.Response(status, stream=_Body(json.dumps(document).encode()))


def hosted_settings(database_url: str, **changes: Any) -> Settings:
    values: dict[str, Any] = {
        "app_mode": "hosted",
        "database_url": database_url,
        "session_secret": SecretStr("test-key-" * 4),
        "session_https_only": True,
        "allowed_hosts": f"{SITE_NAME},www.{SITE_NAME}",
        "public_url": SITE,
        "oidc_issuer": ISSUER,
        "oidc_client_id": CLIENT_ID,
        "oidc_client_secret": SecretStr(CLIENT_SECRET),
        "logto_management_app_id": APP_ID,
        "logto_management_app_secret": SecretStr(APP_SECRET),
        "sentry_dsn": None,
        "langsmith_tracing": False,
        "ai_outage": False,
    }
    return isolated_settings(**{**values, **changes})


def hosted_app(
    database_url: str,
    service: FakeSignInService,
    website_build: Path = WEBSITE_BUILD,
    **changes: Any,
) -> FastAPI:
    """The hosted site on a test database, with `service` as its sign-in service. `changes` are
    settings other than the usual ones."""
    # A test database is SQLite, or public: hosted mode refuses both (tests/unit/test_hosting.py).
    with patch("app.main.check_startup"):
        app = create_app(
            hosted_settings(database_url, **changes),
            sign_in_transport=httpx.MockTransport(service.answer_the_app),
            website_build=website_build,
        )
    sign_in = service.service()
    app.dependency_overrides[get_sign_in] = lambda: sign_in
    return app


def hosted_browser(app: FastAPI) -> CsrfTestClient:
    return CsrfTestClient(app, base_url=SITE)


def service_of(client: CsrfTestClient) -> SignIn:
    return cast(FastAPI, client.app).dependency_overrides[get_sign_in]()


def begin(client: CsrfTestClient, *, prove: bool = False) -> str:
    """Click "Sign in" (or, with `prove`, "Sign in again to delete"): the address at the
    sign-in service."""
    link = "/auth/login?prove=1" if prove else "/auth/login"
    sent = client.get(link, follow_redirects=False)
    assert sent.status_code == 303, sent.text
    return sent.headers["Location"]


def sign_in(
    client: CsrfTestClient,
    service: FakeSignInService,
    claims: Mapping[str, Any] = ADA,
    *,
    prove: bool = False,
) -> httpx2.Response:
    """Sign in from start to end; the answer to the callback."""
    address = service.authorize(begin(client, prove=prove), claims)
    return client.get(address, follow_redirects=False)
