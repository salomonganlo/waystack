"""The MCP server's answers over HTTP, with keys made here: no Logto needed."""

import socket
from collections.abc import Iterator

import httpx2
import pytest
from cryptography.hazmat.primitives.asymmetric import ec

from logto_client import call_whoami
from mcp_server import create_app, running
from tests.test_token_check import ISSUER, Logto, sign


@pytest.fixture
def key() -> ec.EllipticCurvePrivateKey:
    return ec.generate_private_key(ec.SECP384R1())


@pytest.fixture
def url(key: ec.EllipticCurvePrivateKey) -> Iterator[str]:
    with socket.socket() as free:
        free.bind(("127.0.0.1", 0))
        port = free.getsockname()[1]
    resource = f"http://localhost:{port}/mcp"
    app = create_app(issuer=ISSUER, resource=resource, fetch_jwks=Logto(key).fetch)
    with running(app, port=port):
        yield resource


def test_whoami_returns_only_the_callers_subject(url: str, key: ec.EllipticCurvePrivateKey):
    assert call_whoami(url, sign(key, aud=url)) == {"subject": "user-1"}


def test_a_call_without_a_token_points_to_the_metadata(url: str):
    response = httpx2.post(url, json={})

    assert response.status_code == 401
    metadata_url = url.replace("/mcp", "/.well-known/oauth-protected-resource/mcp")
    challenge = response.headers["www-authenticate"]
    assert f'resource_metadata="{metadata_url}"' in challenge
    assert 'scope="mcp:whoami"' in challenge
    metadata = httpx2.get(metadata_url).json()
    assert metadata["resource"] == url
    assert metadata["authorization_servers"] == [ISSUER]
    assert metadata["scopes_supported"] == ["mcp:whoami"]


def test_a_token_for_another_api_is_refused(url: str, key: ec.EllipticCurvePrivateKey):
    headers = {"Authorization": f"Bearer {sign(key, aud='https://other.example.com')}"}
    response = httpx2.post(url, json={}, headers=headers)

    assert response.status_code == 401
    assert 'error="invalid_token"' in response.headers["www-authenticate"]


def test_a_token_without_the_scope_is_forbidden(url: str, key: ec.EllipticCurvePrivateKey):
    headers = {"Authorization": f"Bearer {sign(key, aud=url, scope='openid')}"}
    response = httpx2.post(url, json={}, headers=headers)

    assert response.status_code == 403
    assert 'error="insufficient_scope"' in response.headers["www-authenticate"]


def test_an_unknown_host_name_is_refused(url: str, key: ec.EllipticCurvePrivateKey):
    headers = {"Authorization": f"Bearer {sign(key, aud=url)}", "Host": "evil.example.com"}

    assert httpx2.post(url, json={}, headers=headers).status_code == 421
