"""The hosted MCP process: streamable HTTP at `MCP_PUBLIC_URL`, for assistants with a token.

    uvicorn --factory app.mcp.hosted:serve --host 0.0.0.0 --port 8000

A request goes through, in this order: its host name (400), its token (401, or 503 while the
signing keys are unknown), whether the developer removed the assistant (401), its permissions
(403), its origin (403), then the tool, which looks up the account of the token. Nothing is kept
between requests, so any number of processes can run.
The website's process migrates the database.
"""

import json
import logging
import sys
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from typing import Any
from urllib.parse import urlsplit

import httpx
from mcp.server import MCPServer
from mcp.server.auth.middleware.auth_context import get_access_token
from mcp.server.auth.middleware.bearer_auth import AuthenticatedUser, RequireAuthMiddleware
from mcp.server.auth.provider import AccessToken
from mcp.server.auth.routes import build_resource_metadata_url
from mcp.server.auth.settings import AuthSettings
from mcp.server.mcpserver.exceptions import ToolError
from mcp.server.transport_security import RequestBodyLimitMiddleware, TransportSecuritySettings
from pydantic import AnyHttpUrl
from sqlalchemy import Engine
from sqlmodel import Session
from starlette.applications import Starlette
from starlette.concurrency import run_in_threadpool
from starlette.middleware import Middleware
from starlette.middleware.trustedhost import TrustedHostMiddleware
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.accounts import connected_developer
from app.assistants import Caller, admit
from app.auth.tokens import (
    MIN_INTERVAL_SECONDS,
    InvalidToken,
    IssuerKeys,
    SigningKeysUnavailable,
    TokenVerifier,
)
from app.config import Settings
from app.db import create_db_engine
from app.domain.skill_graph import load_skill_graph
from app.error_reporting import init_error_reporting
from app.hosting import MCP_PATH, UnsafeConfiguration, check_mcp_startup
from app.logs import set_up_logs
from app.mcp.tools import READ, SCOPES, WRITE, WRITE_TOOLS, create_server
from app.models import Developer

MAX_BODY_BYTES = 64 * 1024  # a call holds two numbers, and what the assistant says of itself

NO_ACCOUNT = (
    "This sign-in has no Waystack account that an assistant can use. Sign in on the Waystack"
    " website, which opens one or says what is wrong, then ask again."
)
NO_GRANT = (
    "A valid access token does not say which approval it comes from, so it was refused: every"
    " assistant is, until Logto's custom token claims are set up (docs/hosting-requirements.md)."
)
NO_GRANT_TYPE = (
    "A valid access token does not say whether it was refreshed, so an assistant whose access was"
    " removed cannot be connected again: Logto's custom token claims need the whole script of"
    " docs/hosting-requirements.md."
)
ODD_CLIENT = "A valid access token was refused: its client_id is missing, too long or odd."

logger = logging.getLogger(__name__)


class AssistantTokens:
    """The SDK's token verifier, over the app's own (`app/auth/tokens.py`), which also refuses the
    assistants that the developer removed (`app/assistants.py`)."""

    def __init__(
        self, verifier: TokenVerifier, resource: str, *, issuer: str, engine: Engine
    ) -> None:
        self._verifier = verifier
        self._resource = resource
        self._issuer = issuer
        self._engine = engine
        self._said = set[str]()

    async def verify_token(self, token: str) -> AccessToken | None:
        """What the token says, or None (401). `SigningKeysUnavailable` goes on to
        `KeysUnavailableMiddleware`: a 401 would make people sign in again for nothing."""
        try:
            verified = await self._verifier.verify(token)
        except InvalidToken:
            return None
        if verified.grant_id is None:
            self._say_once(logging.ERROR, NO_GRANT)
            return None
        if verified.client_id is None:
            self._say_once(logging.WARNING, ODD_CLIENT)
            return None
        if verified.is_first is None:
            self._say_once(logging.ERROR, NO_GRANT_TYPE)
        caller = Caller(
            issuer=self._issuer,
            subject=verified.subject,
            client_id=verified.client_id,
            grant_id=verified.grant_id,
            issued_at=verified.issued_at,
            is_first=verified.is_first is True,
        )
        # A 401, unlike a tool's error, has the assistant ask the person to connect it again.
        if not await run_in_threadpool(self._admits, caller):
            return None
        return AccessToken(
            token="",  # nothing needs it any more, and it must not end up in a log
            client_id="",
            scopes=sorted(verified.scopes),
            resource=self._resource,  # the verifier takes no other audience
            subject=verified.subject,
        )

    def _say_once(self, level: int, message: str) -> None:
        """Every call would repeat it: the first one of this process is enough."""
        if message not in self._said:
            self._said.add(message)
            logger.log(level, message)

    def _admits(self, caller: Caller) -> bool:
        with Session(self._engine) as session:
            return admit(session, caller, now=datetime.now(UTC))


class KeysUnavailableMiddleware:
    """Answer 503 when a token cannot be judged now."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        try:
            await self.app(scope, receive, send)
        except SigningKeysUnavailable as error:  # raised before any answer has begun
            answer = JSONResponse(
                {"error": "temporarily_unavailable", "error_description": str(error)},
                status_code=503,
                headers={"Retry-After": str(MIN_INTERVAL_SECONDS)},
            )
            await answer(scope, receive, send)


class WritePermissionMiddleware:
    """Refuse a call of a tool that writes, without the permission, as OAuth does: a 403 tells the
    assistant which permission to ask the person for, where a tool's own error could not. The
    tool checks it again."""

    def __init__(self, app: ASGIApp, resource: AnyHttpUrl) -> None:
        self.app = app
        self._writing = RequireAuthMiddleware(
            app, [READ, WRITE], build_resource_metadata_url(resource), scopes_supported=[*SCOPES]
        )
        self._reading_the_body = RequestBodyLimitMiddleware(self._judge, MAX_BODY_BYTES)

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        # Without a valid token the answer is a 401, whatever the body.
        signed_in = isinstance(scope.get("user"), AuthenticatedUser)
        app = self._reading_the_body if signed_in and scope["method"] == "POST" else self.app
        await app(scope, receive, send)

    async def _judge(self, scope: Scope, receive: Receive, send: Send) -> None:
        first: Message | None = await receive()  # the whole body
        app = self._writing if _calls_a_write_tool(first.get("body", b"")) else self.app

        async def again() -> Message:
            nonlocal first
            message, first = first, None
            return message if message is not None else await receive()

        await app(scope, again, send)


def _calls_a_write_tool(body: bytes) -> bool:
    try:
        call: Any = json.loads(body)
    except (ValueError, RecursionError):
        return False  # the SDK refuses it
    match call:
        case {"method": "tools/call", "params": {"name": str(name)}}:
            return name in WRITE_TOOLS
        case _:
            return False


def create_hosted_app(
    settings: Settings, *, issuer_transport: httpx.AsyncBaseTransport | None = None
) -> Starlette:
    """The ASGI app. `issuer_transport` carries the requests to the sign-in service: tests give
    one that answers itself."""
    set_up_logs()
    check_mcp_startup(settings)
    assert settings.oidc_issuer and settings.mcp_public_url  # `check_mcp_startup` refuses it
    issuer, resource = settings.oidc_issuer, settings.mcp_public_url
    resource_url = AnyHttpUrl(resource)
    host = urlsplit(resource).netloc
    engine = create_db_engine(
        settings.database_url, settings.database_busy_timeout_seconds, migrate=False
    )
    http = httpx.AsyncClient(transport=issuer_transport)
    keys = IssuerKeys(issuer, http)

    def find_developer(session: Session, scope: str) -> Developer:
        caller = get_access_token()
        if caller is None or caller.subject is None or scope not in caller.scopes:
            raise ToolError(f"This needs the permission {scope}: connect Waystack again.")
        developer = connected_developer(session, issuer, caller.subject, now=datetime.now(UTC))
        if developer is None:
            raise ToolError(NO_ACCOUNT)
        return developer

    @asynccontextmanager
    async def lifespan(_: MCPServer) -> AsyncGenerator[None]:
        init_error_reporting(settings)
        try:
            yield
        finally:
            await keys.aclose()
            await http.aclose()
            engine.dispose()

    server = create_server(
        engine,
        load_skill_graph(settings.skill_graph_path),
        settings.limits,
        find_developer,
        token_verifier=AssistantTokens(
            TokenVerifier(keys, audience=resource), resource, issuer=issuer, engine=engine
        ),
        auth=AuthSettings(
            issuer_url=AnyHttpUrl(issuer),
            resource_server_url=resource_url,
            required_scopes=[READ],
            scopes_supported=[*SCOPES],
            validate_token_resource=True,
        ),
        lifespan=lifespan,
    )
    app = server.streamable_http_app(
        streamable_http_path=MCP_PATH,
        stateless_http=True,
        json_response=True,
        max_request_body_size=MAX_BODY_BYTES,
        transport_security=TransportSecuritySettings(
            allowed_hosts=[host, f"{host}:*"], allowed_origins=[f"https://{host}"]
        ),
    )
    # At the end, so after the SDK's own middleware, which checks the token.
    app.user_middleware.append(Middleware(WritePermissionMiddleware, resource=resource_url))
    app.add_middleware(KeysUnavailableMiddleware)
    # Added last, so it runs first: a request under another name reaches nothing else.
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=[host], www_redirect=False)
    return app


def serve() -> Starlette:
    """What the server starts: the app of the environment's settings."""
    try:
        return create_hosted_app(Settings())
    except UnsafeConfiguration as refused:
        sys.exit(str(refused))  # the message alone: a traceback would bury it
