#!/usr/bin/env python3
"""Run the local half of the Logto sign-in trial (#257). See README.md for the order.

Nothing here prints a secret, a token or a password hash.
"""

import argparse
import base64
import contextlib
import getpass
import json
import secrets
import subprocess
import sys
import time
from collections.abc import Callable
from typing import Any

import httpx2
import jwt
import uvicorn
from argon2 import PasswordHasher

import stack
from logto_client import (
    CALLBACK,
    MAIL_PORT,
    LogtoError,
    MailCatcher,
    ManagementApi,
    Tokens,
    UserSession,
    call_whoami,
)
from mcp_server import PORT, SCOPE, create_app, running
from token_check import CLOCK_SKEW_SECONDS

OTHER_RESOURCE = "http://localhost:23003/another-api"
CHECK_CLIENT = "Trial checks"
SHORT_LIFETIME = 3  # seconds, for the expiry check
IDLE_WAIT = 60


class Failed(Exception):
    """A criterion was not met; the message is safe to print."""


def require(condition: object, problem: str) -> None:
    if not condition:
        raise Failed(problem)


def is_local(settings: dict[str, str]) -> bool:
    return settings["TRIAL_ENDPOINT"] == stack.LOCAL_ADDRESSES["TRIAL_ENDPOINT"]


def management_api(settings: dict[str, str]) -> ManagementApi:
    if "TRIAL_M2M_ID" not in settings:
        raise stack.StackError("No machine-to-machine app yet: see `trial.py credentials`")
    return ManagementApi(
        settings["TRIAL_ENDPOINT"], settings["TRIAL_M2M_ID"], settings["TRIAL_M2M_SECRET"]
    )


# --- Configuration -------------------------------------------------------------------------------


def save_credentials() -> None:
    """Store the machine-to-machine app's ID and secret, typed at a hidden prompt."""
    settings = stack.load_settings()
    settings["TRIAL_M2M_ID"] = input("App ID: ").strip()
    settings["TRIAL_M2M_SECRET"] = getpass.getpass("App secret (hidden): ").strip()
    with management_api(settings) as api:
        api.call("GET", "roles?page=1&page_size=1")
    stack.save_settings(settings)
    print("Saved: the app can use the Management API.")


def configure() -> None:
    """Set Logto up for the trial through the Management API. Safe to repeat."""
    settings = stack.load_settings()
    local = is_local(settings)
    with management_api(settings) as api:
        api_name = settings["TRIAL_RESOURCE"]
        resource = api.find_or_create(
            "resources", {"name": "Trial MCP server", "indicator": api_name}, same="indicator"
        )
        scope = api.find_or_create(
            f"resources/{resource['id']}/scopes",
            {"name": SCOPE, "description": "See your own subject ID"},
            same="name",
        )
        # A default role gives every new user the scope. Without a role, sign-in works but the
        # token carries no scope and the MCP server answers 403.
        role = {
            "name": "Trial user",
            "description": "Every user of the sign-in trial",
            "type": "User",
            "isDefault": True,
            "scopeIds": [scope["id"]],
        }
        api.find_or_create("roles", role, same="name")
        # Dynamic apps: Claude and ChatGPT identify themselves by a URL. The second switch lets a
        # client that asks for `offline_access` without `prompt=consent` still get a refresh token.
        api.call(
            "PATCH", "configs/cimd", {"enabled": True, "addConsentPromptForOfflineAccess": True}
        )
        granted = api.call("GET", "cimd/user-consent-scopes")["resourceScopes"]
        if all(item["resource"]["id"] != resource["id"] for item in granted):
            api.call("POST", "cimd/user-consent-scopes", {"resourceScopes": [scope["id"]]})
        if local:
            configure_checks(api, settings)
        if any(item["type"] == "Email" for item in api.call("GET", "connectors")):
            api.call("PATCH", "sign-in-exp", EMAIL_AND_PASSWORD)
        else:
            print("No email connector yet: add one in the console, then run this again.")
    print("Logto is configured for the trial.")


EMAIL_AND_PASSWORD = {
    "signInMode": "SignInAndRegister",
    "signUp": {"identifiers": ["email"], "password": True, "verify": True},
    "signIn": {
        "methods": [
            {
                "identifier": "email",
                "password": True,
                "verificationCode": False,
                "isPasswordPrimary": True,
            }
        ]
    },
}


def configure_checks(api: ManagementApi, settings: dict[str, str]) -> None:
    """Add what only the local checks need: a second API, a client and the mail catcher."""
    other = {"name": "Another API", "indicator": OTHER_RESOURCE}
    api.find_or_create("resources", other, same="indicator")
    client = {
        "name": CHECK_CLIENT,
        "type": "Native",
        "oidcClientMetadata": {"redirectUris": [CALLBACK], "postLogoutRedirectUris": []},
    }
    api.find_or_create("applications", client, same="name")
    mail = {
        "connectorId": "http-email",
        "config": {
            "endpoint": f"http://host.docker.internal:{MAIL_PORT}/",
            "authorization": settings["TRIAL_MAIL_KEY"],
        },
    }
    api.find_or_create("connectors", mail, same="connectorId", fixed=True)


# --- Checks --------------------------------------------------------------------------------------


def missing_from_discovery(metadata: dict[str, Any], issuer: str) -> list[str]:
    """What Claude or ChatGPT needs from the sign-in metadata and does not find."""

    def lists(field: str, value: str) -> bool:
        return value in metadata.get(field, [])

    needs = {
        "the exact issuer": metadata.get("issuer") == issuer,
        "an authorization endpoint": metadata.get("authorization_endpoint"),
        "a token endpoint": metadata.get("token_endpoint"),
        "PKCE with S256": lists("code_challenge_methods_supported", "S256"),
        "client ID metadata documents": metadata.get("client_id_metadata_document_supported"),
        "public clients (`none`)": lists("token_endpoint_auth_methods_supported", "none"),
        "authorization codes": lists("grant_types_supported", "authorization_code"),
        "refresh tokens": lists("grant_types_supported", "refresh_token"),
        "the offline_access scope": lists("scopes_supported", "offline_access"),
        "`iss` in the answer": metadata.get("authorization_response_iss_parameter_supported"),
    }
    return [need for need, met in needs.items() if not met]


def discovery_urls(issuer: str) -> list[str]:
    """Where an MCP client looks for the metadata of an issuer with a path, in order."""
    origin, _, path = issuer.rpartition("/")
    return [
        f"{origin}/.well-known/oauth-authorization-server/{path}",
        f"{origin}/.well-known/openid-configuration/{path}",
        f"{issuer}/.well-known/openid-configuration",
    ]


def check_discovery(issuer: str) -> str:
    skipped = []
    for url in discovery_urls(issuer):
        response = httpx2.get(url, timeout=10)
        try:
            metadata = response.json() if response.status_code == 200 else None
        except ValueError:
            metadata = None
        if isinstance(metadata, dict):
            missing = missing_from_discovery(metadata, issuer)
            require(not missing, "missing " + ", ".join(missing))
            note = f"; not at the {len(skipped)} addresses tried before it" if skipped else ""
            return f"found at {httpx2.URL(url).path}{note}"
        skipped.append(url)
    raise Failed("no metadata at any address an MCP client tries")


def check_challenge(resource: str, issuer: str) -> str:
    refusal = httpx2.post(resource, json={}, timeout=10)
    challenge = refusal.headers.get("www-authenticate", "")
    require(refusal.status_code == 401, f"expected 401, got {refusal.status_code}")
    require("resource_metadata=" in challenge, "the 401 does not point to the metadata")
    metadata = httpx2.get(challenge.split('resource_metadata="')[1].split('"')[0]).json()
    require(metadata["resource"] == resource, "the metadata names another resource")
    require(metadata["authorization_servers"] == [issuer], "the metadata names another issuer")
    return "401 with a pointer to correct metadata"


def unsigned(token: str) -> str:
    header = {"alg": "none", "typ": "at+jwt", "kid": jwt.get_unverified_header(token)["kid"]}
    encoded = base64.urlsafe_b64encode(json.dumps(header).encode()).rstrip(b"=").decode()
    return f"{encoded}.{token.split('.')[1]}."


def tampered(token: str) -> str:
    """The same token with its lifetime extended, under the old signature."""
    header, payload, signature = token.split(".")
    claims = json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))
    claims["exp"] += 86400
    forged = base64.urlsafe_b64encode(json.dumps(claims).encode()).rstrip(b"=").decode()
    return f"{header}.{forged}.{signature}"


class LocalChecks:
    """The criteria, in an order where later ones reuse the account the first ones create."""

    def __init__(self, settings: dict[str, str], api: ManagementApi, mail: MailCatcher) -> None:
        self._endpoint = settings["TRIAL_ENDPOINT"]
        self._resource = settings["TRIAL_RESOURCE"]
        self._issuer = f"{self._endpoint}/oidc"
        self._api = api
        self._mail = mail
        apps = api.call("GET", "applications?page=1&page_size=100")
        client = next((app for app in apps if app["name"] == CHECK_CLIENT), None)
        if client is None:
            raise stack.StackError("The checks' client is missing: run `trial.py setup` first")
        self._client_id: str = client["id"]
        self._email = f"trial-{secrets.token_hex(6)}@example.com"
        self._phrase = secrets.token_urlsafe(18)
        self._subject = ""
        self._tokens: Tokens | None = None

    def criteria(self) -> list[tuple[str, Callable[[], str]]]:
        return [
            ("Token rules, with keys made on this machine (wrong issuer included)", unit_tests),
            ("Metadata has what Claude and ChatGPT need", self.discovery),
            ("A call without a token is sent to sign-in", self.challenge),
            ("Email and password sign-up, email confirmed by code", self.sign_up),
            ("Email and password sign-in; a wrong password is refused", self.sign_in),
            ("A token for this API is accepted; whoami returns the caller", self.right_token),
            ("A token for another API is refused", self.wrong_audience),
            ("Unsigned and tampered tokens are refused", self.forged),
            ("An expired token is refused", self.expired),
            ("Refresh gives a new token that works", self.refresh),
            ("Password hashes can be exported in a standard format", self.password_hash),
            ("Valid tokens still work while Logto is stopped", self.outage),
            ("Backup, restore to an empty database, same sign-in works", self.restore),
            ("Memory use, idle and under light load", self.memory),
        ]

    def _session(self) -> UserSession:
        return UserSession(self._endpoint, self._client_id, self._resource, SCOPE)

    def _signed_in(self) -> Tokens:
        require(self._tokens, "needs the sign-in above")
        assert self._tokens
        return self._tokens

    def _status(self, bearer: str) -> int:
        headers = {"Authorization": f"Bearer {bearer}"}
        return httpx2.post(self._resource, json={}, headers=headers, timeout=15).status_code

    def _require_refused(self, bearer: str, kind: str) -> None:
        require(self._status(bearer) == 401, f"{kind} token was not refused with 401")

    def _require_accepted(self, bearer: str) -> None:
        require(
            call_whoami(self._resource, bearer) == {"subject": self._subject},
            "whoami did not return exactly the caller's subject",
        )

    def discovery(self) -> str:
        return check_discovery(self._issuer)

    def challenge(self) -> str:
        return check_challenge(self._resource, self._issuer)

    def sign_up(self) -> str:
        with self._session() as session:
            self._tokens = session.sign_up(self._email, self._phrase, self._mail.code_for)
        self._subject = self._tokens.subject
        require(self._subject, "no subject in the ID token")
        return "account created"

    def sign_in(self) -> str:
        with self._session() as session:
            self._tokens = session.sign_in(self._email, self._phrase)
        require(self._tokens.subject == self._subject, "signed in as another user")
        try:
            with self._session() as session:
                session.sign_in(self._email, self._phrase + "x")
        except LogtoError as error:
            require(error.status in (400, 401, 422), f"unexpected answer: {error}")
            return f"same user; wrong password: {error.status} {error.code}"
        raise Failed("a wrong password was accepted")

    def right_token(self) -> str:
        self._require_accepted(self._signed_in().access)
        return "subject matches the ID token"

    def wrong_audience(self) -> str:
        self._signed_in()
        with UserSession(self._endpoint, self._client_id, OTHER_RESOURCE, "") as session:
            other = session.sign_in(self._email, self._phrase)
        audience = jwt.decode(other.access, options={"verify_signature": False})["aud"]
        require(audience == OTHER_RESOURCE, "Logto did not issue a token for the other API")
        self._require_refused(other.access, "another API's")
        return "a real, signed Logto token for another API"

    def forged(self) -> str:
        real = self._signed_in().access
        self._require_refused(unsigned(real), "an unsigned")
        self._require_refused(tampered(real), "a tampered")
        return "both made from a real token"

    def expired(self) -> str:
        resources = self._api.call("GET", "resources?page=1&page_size=100")
        ours = next(item for item in resources if item["indicator"] == self._resource)
        path = f"resources/{ours['id']}"
        self._api.call("PATCH", path, {"accessTokenTtl": SHORT_LIFETIME})
        try:
            with self._session() as session:
                short = session.sign_in(self._email, self._phrase).access
        finally:
            self._api.call("PATCH", path, {"accessTokenTtl": ours["accessTokenTtl"]})
        claims = jwt.decode(short, options={"verify_signature": False})
        lifetime = claims["exp"] - claims["iat"]
        require(lifetime == SHORT_LIFETIME, f"Logto still issues {lifetime} s tokens")
        self._require_accepted(short)
        time.sleep(SHORT_LIFETIME + CLOCK_SKEW_SECONDS + 1)
        self._require_refused(short, "an expired")
        return "accepted while valid, refused after"

    def refresh(self) -> str:
        before = self._signed_in()
        with self._session() as session:
            self._tokens = session.renew(before)
        require(self._tokens.access != before.access, "the same access token came back")
        self._require_accepted(self._tokens.access)
        rotated = self._tokens.refresh != before.refresh
        return "refresh token " + ("replaced too" if rotated else "kept (not rotated)")

    def password_hash(self) -> str:
        rows = stack.query(
            "select password_encryption_method, password_encrypted from users"
            " where primary_email = :'email';",
            email=self._email,
        )
        require(len(rows) == 1, "the account's row was not found")
        method, _, digest = rows[0].partition("|")
        # Raises when an independent library cannot confirm the password against the hash.
        PasswordHasher().verify(digest, self._phrase)
        return f"{method}, confirmed by a library other than Logto's"

    def outage(self) -> str:
        bearer = self._signed_in().access
        self._require_accepted(bearer)
        stack.stop("logto")
        try:
            with contextlib.suppress(httpx2.TransportError):
                httpx2.get(f"{self._issuer}/jwks", timeout=3)
                raise Failed("Logto still answers, so this proves nothing")
            self._require_accepted(bearer)
        finally:
            stack.start("logto")
        return "keys came from the API's memory"

    def restore(self) -> str:
        old = self._signed_in().access
        stack.back_up()
        stack.stop("logto")
        try:
            stack.restore_to_empty_database()
            with self._session() as session:
                restored = session.sign_in(self._email, self._phrase)
            require(restored.subject == self._subject, "the subject changed")
            self._require_accepted(restored.access)
            self._require_accepted(old)
            keys = httpx2.get(f"{self._issuer}/jwks", timeout=10).json()["keys"]
            key_id = jwt.get_unverified_header(old)["kid"]
            require(key_id in [key["kid"] for key in keys], "the signing key changed")
        finally:
            stack.remove_restored()
            stack.start("logto")
        return "same subject and signing key"

    def memory(self) -> str:
        time.sleep(IDLE_WAIT)
        idle = stack.memory()
        for _ in range(20):
            with self._session() as session:
                bearer = session.sign_in(self._email, self._phrase).access
            for _ in range(5):
                httpx2.get(f"{self._issuer}/.well-known/openid-configuration", timeout=10)
            self._require_accepted(bearer)
        loaded = stack.memory()
        return "; ".join(f"{name} {idle[name]} idle, {loaded[name]} loaded" for name in idle)


def unit_tests() -> str:
    command = [sys.executable, "-m", "pytest", "-q", "--no-header"]
    result = subprocess.run(command, cwd=stack.HERE, capture_output=True, text=True)
    summary = (result.stdout.strip().splitlines() or ["no output"])[-1]
    require(result.returncode == 0, summary)
    return summary


def report(criteria: list[tuple[str, Callable[[], str]]]) -> bool:
    """Run each criterion, print one line for each, and say whether all passed."""
    passed = 0
    for name, criterion in criteria:
        try:
            line = f"PASS  {name}: {criterion()}"
            passed += 1
        except (Failed, LogtoError, stack.StackError, TimeoutError) as error:
            line = f"FAIL  {name}: {error}"
        except Exception as error:  # one broken check must not hide the others
            # The kind only: an unforeseen message could quote a token.
            line = f"FAIL  {name}: {type(error).__name__}"
        print(line, flush=True)
    print(f"{passed} of {len(criteria)} passed")
    return passed == len(criteria)


def check(*, public: bool) -> bool:
    settings = stack.load_settings()
    resource, issuer = settings["TRIAL_RESOURCE"], f"{settings['TRIAL_ENDPOINT']}/oidc"
    if public:
        return report(
            [
                ("Metadata has what Claude and ChatGPT need", lambda: check_discovery(issuer)),
                (
                    "A call without a token is sent to sign-in",
                    lambda: check_challenge(resource, issuer),
                ),
            ]
        )
    if not is_local(settings):
        raise stack.StackError("These settings are public: use `trial.py check --public`")
    mail = MailCatcher()
    app = create_app(issuer=issuer, resource=resource)
    with (
        management_api(settings) as api,
        mail.running(settings["TRIAL_MAIL_KEY"]),
        running(app),
    ):
        return report(LocalChecks(settings, api, mail).criteria())


def serve() -> None:
    """Run the MCP server in the foreground, for Claude and ChatGPT to connect to."""
    settings = stack.load_settings()
    issuer = f"{settings['TRIAL_ENDPOINT']}/oidc"
    app = create_app(issuer=issuer, resource=settings["TRIAL_RESOURCE"])
    uvicorn.run(app, host="127.0.0.1", port=PORT)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    init = commands.add_parser("init", help="generate the settings file with new secrets")
    init.add_argument("--public", action="store_true", help="use the public addresses")
    commands.add_parser("up", help="start Logto and Postgres (images must be on this machine)")
    commands.add_parser("credentials", help="store the machine-to-machine app's ID and secret")
    commands.add_parser("setup", help="configure Logto; safe to repeat")
    checks = commands.add_parser("check", help="print PASS or FAIL for each criterion")
    checks.add_argument("--public", action="store_true", help="only the public addresses' checks")
    commands.add_parser("serve", help="run the MCP server in the foreground")
    commands.add_parser("backup", help="save the database and its roles in .local/backup")
    commands.add_parser("down", help="remove this trial's containers, volumes, settings, backups")
    arguments = parser.parse_args()
    try:
        match arguments.command:
            case "init":
                stack.create_settings(public=arguments.public)
                print(f"Settings written to {stack.SETTINGS.relative_to(stack.HERE)}")
            case "up":
                stack.start("logto")
                print("Logto is up. Admin console: http://localhost:23002")
            case "credentials":
                save_credentials()
            case "setup":
                configure()
            case "check":
                return 0 if check(public=arguments.public) else 1
            case "serve":
                serve()
            case "backup":
                stack.back_up()
                print(f"Backup written to {stack.BACKUP.relative_to(stack.HERE)}")
            case "down":
                stack.tear_down()
                print("Removed the trial's containers, volumes, settings and backups.")
    except (stack.StackError, LogtoError, httpx2.TransportError) as error:
        print(f"error: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
