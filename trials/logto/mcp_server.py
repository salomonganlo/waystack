"""A minimal remote MCP server behind Logto sign-in, with one tool: `whoami`.

The MCP SDK serves the protected resource metadata and answers 401 and 403 with a
`WWW-Authenticate` header; `token_check` decides which tokens are valid.
"""

import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from urllib.parse import urlsplit

import uvicorn
from mcp.server import MCPServer
from mcp.server.auth.middleware.auth_context import get_access_token
from mcp.server.auth.settings import AuthSettings
from mcp.server.transport_security import TransportSecuritySettings
from pydantic import AnyHttpUrl
from starlette.applications import Starlette

from token_check import FetchJwks, KeyCache, LogtoTokenVerifier, fetch_from

PORT = 23003
SCOPE = "mcp:whoami"


def create_app(*, issuer: str, resource: str, fetch_jwks: FetchJwks | None = None) -> Starlette:
    """Build the server for the public address `resource` (it must end in `/mcp`)."""
    keys = KeyCache(fetch_jwks or fetch_from(f"{issuer}/jwks"))
    server = MCPServer(
        "Waystack sign-in trial",
        token_verifier=LogtoTokenVerifier(issuer=issuer, resource=resource, keys=keys),
        auth=AuthSettings(
            issuer_url=AnyHttpUrl(issuer),
            resource_server_url=AnyHttpUrl(resource),
            required_scopes=[SCOPE],
            # Named in the 401 too, so clients know what to ask for.
            scopes_supported=[SCOPE],
            validate_token_resource=True,
        ),
    )

    # ChatGPT reads each tool's sign-in needs from `securitySchemes`.
    @server.tool(meta={"securitySchemes": [{"type": "oauth2", "scopes": [SCOPE]}]})
    def whoami() -> dict[str, str]:
        """Return the signed-in caller's own subject ID, and nothing else."""
        caller = get_access_token()
        if caller is None or caller.subject is None:
            raise PermissionError("Not signed in")
        return {"subject": caller.subject}

    return server.streamable_http_app(
        stateless_http=True,
        json_response=True,
        # The SDK refuses unknown Host headers; list the public name next to the local ones.
        transport_security=TransportSecuritySettings(
            allowed_hosts=[urlsplit(resource).netloc, "localhost:*", "127.0.0.1:*"],
        ),
    )


@contextmanager
def running(app: Starlette, *, port: int = PORT) -> Iterator[None]:
    """Serve `app` on 127.0.0.1 in a background thread for the length of the `with` block."""
    config = uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning")
    server = uvicorn.Server(config)
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    deadline = time.monotonic() + 10
    while not server.started:
        if not thread.is_alive() or time.monotonic() > deadline:
            raise RuntimeError(f"The MCP server did not start; is port {port} in use?")
        time.sleep(0.05)
    try:
        yield
    finally:
        server.should_exit = True
        thread.join(timeout=10)
