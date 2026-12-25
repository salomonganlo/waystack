"""What the checks do as an administrator, as a user in a browser, and as an MCP client.

Sign-up and sign-in use Logto's Experience API, the documented API behind its own sign-in page.
"""

import asyncio
import base64
import hashlib
import json
import queue
import secrets
import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Self
from urllib.parse import parse_qs, urlsplit

import httpx2
import jwt
from mcp import Client
from mcp.client.streamable_http import streamable_http_client

MANAGEMENT_API = "https://default.logto.app/api"  # the fixed name of every self-hosted one
CALLBACK = "http://127.0.0.1:23005/callback"  # nothing listens: the code is read from the redirect
MAIL_PORT = 23004


class LogtoError(Exception):
    """An unexpected answer from Logto, described without its body: that can hold tokens."""

    def __init__(self, response: httpx2.Response) -> None:
        self.status = response.status_code
        try:
            body = response.json()
        except ValueError:
            body = {}
        self.code = str(body.get("code") or body.get("error") or "") if body else ""
        request = response.request
        super().__init__(f"{request.method} {request.url.path}: {self.status} {self.code}")


def checked(response: httpx2.Response, *statuses: int) -> httpx2.Response:
    if response.status_code not in (statuses or (200, 201, 204)):
        raise LogtoError(response)
    return response


def json_of(response: httpx2.Response) -> Any:
    """The JSON of an answer; None for an empty one or a plain "Created"."""
    is_json = "json" in response.headers.get("content-type", "")
    return response.json() if is_json else None


class ManagementApi:
    """Logto's Management API, signed in as the machine-to-machine app the owner created."""

    def __init__(self, endpoint: str, app_id: str, app_secret: str) -> None:
        self._http = httpx2.Client(base_url=endpoint, timeout=30)
        answer = self._http.post(
            "/oidc/token",
            auth=(app_id, app_secret),
            data={
                "grant_type": "client_credentials",
                "resource": MANAGEMENT_API,
                "scope": "all",
            },
        )
        bearer = checked(answer).json()["access_token"]
        self._http.headers["Authorization"] = f"Bearer {bearer}"

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *_: object) -> None:
        self._http.close()

    def call(self, method: str, path: str, body: dict[str, Any] | None = None) -> Any:
        response = checked(self._http.request(method, f"/api/{path}", json=body))
        return json_of(response)

    def find_or_create(
        self, path: str, body: dict[str, Any], *, same: str, fixed: bool = False
    ) -> dict[str, Any]:
        """Return the item of the list at `path` whose `same` field matches, or create it."""
        existing = self.call("GET", path if fixed else f"{path}?page=1&page_size=100")
        found = next((item for item in existing if item[same] == body[same]), None)
        return found or self.call("POST", path, body)


@dataclass(frozen=True)
class Tokens:
    access: str
    refresh: str | None
    subject: str


class UserSession:
    """One user in one fresh browser, signing in to the checks' own public client with PKCE."""

    def __init__(
        self,
        endpoint: str,
        client_id: str,
        resource: str,
        scope: str,
        transport: httpx2.BaseTransport | None = None,
    ) -> None:
        self._endpoint = endpoint
        self._client_id = client_id
        self._resource = resource
        self._scope = scope
        self._verifier = secrets.token_urlsafe(48)
        self._state = secrets.token_urlsafe(16)
        self._http = httpx2.Client(base_url=endpoint, timeout=30, transport=transport)

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *_: object) -> None:
        self._http.close()

    def sign_up(self, email: str, password: str, read_code: Callable[[str], str]) -> Tokens:
        """Create an account: prove the email with a code, then choose a password."""
        self._begin("Register")
        identifier = {"type": "email", "value": email}
        sent = self._experience(
            "verification/verification-code",
            {"identifier": identifier, "interactionEvent": "Register"},
        )
        proof = {"verificationId": sent["verificationId"]}
        self._experience(
            "verification/verification-code/verify",
            {"identifier": identifier, "code": read_code(email), **proof},
        )
        try:
            self._experience("identification", proof)
        except LogtoError as error:
            # Expected: the account still needs its password.
            if error.code != "user.missing_profile":
                raise
        self._experience("profile", {"type": "password", "value": password})
        self._experience("identification", {})
        return self._finish()

    def sign_in(self, email: str, password: str) -> Tokens:
        self._begin("SignIn")
        proof = self._experience(
            "verification/password",
            {"identifier": {"type": "email", "value": email}, "password": password},
        )
        self._experience("identification", {"verificationId": proof["verificationId"]})
        return self._finish()

    def renew(self, tokens: Tokens) -> Tokens:
        """Trade the refresh token for new tokens."""
        if tokens.refresh is None:
            raise ValueError("Logto issued no refresh token")
        return self._tokens(
            {"grant_type": "refresh_token", "refresh_token": tokens.refresh},
            subject=tokens.subject,
        )

    def _begin(self, event: str) -> None:
        digest = hashlib.sha256(self._verifier.encode()).digest()
        start = self._http.get(
            "/oidc/auth",
            params={
                "client_id": self._client_id,
                "redirect_uri": CALLBACK,
                "response_type": "code",
                "scope": f"openid offline_access {self._scope}".strip(),
                "resource": self._resource,
                "prompt": "consent",  # without it Logto drops offline_access: no refresh token
                "state": self._state,
                "code_challenge": base64.urlsafe_b64encode(digest).rstrip(b"=").decode(),
                "code_challenge_method": "S256",
            },
        )
        checked(start, 303)
        checked(self._http.put("/api/experience", json={"interactionEvent": event}))

    def _experience(self, path: str, body: dict[str, Any]) -> Any:
        response = checked(self._http.post(f"/api/experience/{path}", json=body))
        return json_of(response)

    def _finish(self) -> Tokens:
        """Follow the redirects through the automatic consent back to the client."""
        location = self._experience("submit", {})["redirectTo"]
        for _ in range(10):
            if location.startswith(CALLBACK):
                break
            response = checked(self._http.get(location), 302, 303)
            location = str(response.url.join(response.headers["location"]))
        answer = parse_qs(urlsplit(location).query)
        if "code" not in answer or answer.get("state") != [self._state]:
            raise ValueError(f"Sign-in ended without a code: {answer.get('error', 'unknown')}")
        return self._tokens(
            {
                "grant_type": "authorization_code",
                "code": answer["code"][0],
                "redirect_uri": CALLBACK,
                "code_verifier": self._verifier,
            }
        )

    def _tokens(self, grant: dict[str, str], *, subject: str = "") -> Tokens:
        # Without `resource` here too, Logto answers with a token that is not a JWT.
        form = {**grant, "client_id": self._client_id, "resource": self._resource}
        body = checked(self._http.post("/oidc/token", data=form)).json()
        if "id_token" in body:
            claims = jwt.decode(body["id_token"], options={"verify_signature": False})
            subject = claims["sub"]
        return Tokens(body["access_token"], body.get("refresh_token"), subject)


class MailCatcher:
    """Receives the emails Logto's HTTP email connector sends, so a check can read the code."""

    def __init__(self) -> None:
        self._messages: queue.Queue[dict[str, Any]] = queue.Queue()

    def code_for(self, email: str) -> str:
        try:
            while True:
                message = self._messages.get(timeout=20)
                if message.get("to") == email:
                    return str(message["payload"]["code"])
        except queue.Empty:
            raise TimeoutError("Logto sent no verification code to the mail catcher") from None

    @contextmanager
    def running(self, key: str) -> Iterator[Self]:
        messages = self._messages

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self) -> None:
                allowed = secrets.compare_digest(self.headers.get("Authorization", ""), key)
                body = self.rfile.read(min(int(self.headers.get("Content-Length", 0)), 65536))
                if allowed:
                    messages.put(json.loads(body))
                self.send_response(200 if allowed else 401)
                self.end_headers()

            def log_message(self, format: str, *args: Any) -> None:
                """Stay quiet: only the PASS/FAIL lines matter."""

        server = ThreadingHTTPServer(("127.0.0.1", MAIL_PORT), Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            yield self
        finally:
            server.shutdown()
            server.server_close()


def call_whoami(url: str, bearer: str) -> dict[str, Any]:
    """Connect to the MCP server as a client with this access token and call `whoami`."""

    async def call() -> dict[str, Any]:
        headers = {"Authorization": f"Bearer {bearer}"}
        async with (
            httpx2.AsyncClient(headers=headers, timeout=30) as http,
            Client(streamable_http_client(url, http_client=http)) as client,
        ):
            result = await client.call_tool("whoami", {})
            if result.is_error or result.structured_content is None:
                raise RuntimeError("whoami failed")
            return result.structured_content

    return asyncio.run(call())
