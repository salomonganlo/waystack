"""The parts of the trial that run without Logto or Docker."""

import stat
from pathlib import Path
from urllib.parse import parse_qs

import httpx2
import jwt
import pytest

import stack
from logto_client import CALLBACK, LogtoError, UserSession
from trial import discovery_urls, missing_from_discovery

ENDPOINT = "http://localhost:23001"
ISSUER = f"{ENDPOINT}/oidc"
RESOURCE = "http://localhost:23003/mcp"

# The fields that matter from Logto 1.47.0's own discovery test, with dynamic apps switched on.
DISCOVERY = {
    "issuer": ISSUER,
    "authorization_endpoint": f"{ISSUER}/auth",
    "token_endpoint": f"{ISSUER}/token",
    "code_challenge_methods_supported": ["S256"],
    "client_id_metadata_document_supported": True,
    "token_endpoint_auth_methods_supported": ["client_secret_basic", "none"],
    "grant_types_supported": ["authorization_code", "refresh_token"],
    "scopes_supported": ["openid", "offline_access"],
    "authorization_response_iss_parameter_supported": True,
}


def test_discovery_of_logto_with_dynamic_apps_is_complete():
    assert missing_from_discovery(DISCOVERY, ISSUER) == []


def test_discovery_names_what_is_missing():
    without = {k: v for k, v in DISCOVERY.items() if not k.startswith("client_id_metadata")}

    assert missing_from_discovery(without, ISSUER) == ["client ID metadata documents"]
    assert "the exact issuer" in missing_from_discovery(DISCOVERY, f"{ISSUER}/")


def test_discovery_urls_follow_the_mcp_order():
    assert discovery_urls(ISSUER) == [
        f"{ENDPOINT}/.well-known/oauth-authorization-server/oidc",
        f"{ENDPOINT}/.well-known/openid-configuration/oidc",
        f"{ENDPOINT}/oidc/.well-known/openid-configuration",
    ]


@pytest.fixture
def settings_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    path = tmp_path / "local" / "trial-settings"
    monkeypatch.setattr(stack, "SETTINGS", path)
    return path


def test_settings_are_private_new_each_time_and_never_overwritten(settings_file: Path):
    stack.create_settings(public=True)
    first = stack.load_settings()

    assert stat.S_IMODE(settings_file.stat().st_mode) == 0o600
    assert first["TRIAL_ENDPOINT"] == "https://auth.waystack.trustgoms.com"
    assert first["TRIAL_DB_PASSWORD"] != first["TRIAL_MAIL_KEY"]
    with pytest.raises(stack.StackError, match="already exist"):
        stack.create_settings(public=False)


def test_a_setting_that_would_break_the_file_is_refused(settings_file: Path):
    with pytest.raises(stack.StackError, match="TRIAL_M2M_ID"):
        stack.save_settings({"TRIAL_M2M_ID": "it's\nbroken"})
    assert not settings_file.exists()


def test_the_backup_keeps_logtos_roles_but_not_the_owner():
    roles = (
        "CREATE ROLE logto_tenant_logto;\n"
        "CREATE ROLE logto_trial;\n"
        "ALTER ROLE logto_trial WITH SUPERUSER;\n"
        "GRANT logto_tenant_logto TO logto_tenant_logto_admin GRANTED BY logto_trial;\n"
    )

    kept = stack.without_owner_role(roles).splitlines()

    assert kept == [roles.splitlines()[0], roles.splitlines()[3]]


class FakeLogto:
    """Answers the sign-in requests the way Logto 1.47.0's own integration tests expect."""

    def __init__(self) -> None:
        self.forms: list[dict[str, list[str]]] = []
        self.state = ""

    def __call__(self, request: httpx2.Request) -> httpx2.Response:
        path = request.url.path
        if path == "/oidc/auth":
            self.state = request.url.params["state"]
            assert request.url.params["code_challenge_method"] == "S256"
            cookie = {"set-cookie": "_interaction=one; path=/; httponly"}
            return httpx2.Response(303, headers={"location": "/sign-in", **cookie})
        if path.startswith("/api/experience"):
            assert "_interaction=one" in request.headers["cookie"]
            return self._experience(path, request)
        if path == "/oidc/auth/one":
            return httpx2.Response(303, headers={"location": "/consent?app_id=client"})
        if path == "/consent":
            return httpx2.Response(303, headers={"location": f"{ENDPOINT}/oidc/auth/two"})
        if path == "/oidc/auth/two":
            target = f"{CALLBACK}?code=the-code&state={self.state}&iss={ISSUER}"
            return httpx2.Response(303, headers={"location": target})
        assert path == "/oidc/token"
        self.forms.append(parse_qs(request.content.decode()))
        id_token = jwt.encode({"sub": "user-1"}, "k" * 32, algorithm="HS256")
        number = len(self.forms)
        body = {"access_token": f"a{number}", "refresh_token": f"r{number}", "id_token": id_token}
        return httpx2.Response(200, json=body)

    def _experience(self, path: str, request: httpx2.Request) -> httpx2.Response:
        if path.endswith("/submit"):
            return httpx2.Response(200, json={"redirectTo": f"{ENDPOINT}/oidc/auth/one"})
        if path.endswith("/verification/password"):
            if b"wrong" in request.content:
                error = {"code": "session.invalid_credentials"}
                return httpx2.Response(422, json=error)
            return httpx2.Response(200, json={"verificationId": "v"})
        return httpx2.Response(204)


def session(logto: FakeLogto) -> UserSession:
    transport = httpx2.MockTransport(logto)
    return UserSession(ENDPOINT, "client", RESOURCE, "mcp:whoami", transport)


def test_sign_in_and_refresh_ask_for_this_api_only():
    logto = FakeLogto()
    with session(logto) as user:
        tokens = user.sign_in("trial@example.com", "right")
        renewed = user.renew(tokens)

    assert (tokens.subject, tokens.access, renewed.access) == ("user-1", "a1", "a2")
    assert [form["resource"] for form in logto.forms] == [[RESOURCE], [RESOURCE]]
    assert logto.forms[1]["refresh_token"] == ["r1"]


def test_a_refused_sign_in_reports_the_code_only():
    with session(FakeLogto()) as user, pytest.raises(LogtoError) as refusal:
        user.sign_in("trial@example.com", "wrong")

    assert refusal.value.code == "session.invalid_credentials"
    assert "wrong" not in str(refusal.value)
