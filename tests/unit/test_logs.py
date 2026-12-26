"""What a started app writes to its log. In a process of its own: pytest sets up logging too."""

import subprocess
import sys
from base64 import b64encode

import pytest

STARTED = """
import asyncio, logging
from decimal import Decimal
{setup}
from app.config import Settings
from app.main import create_app
from app.llm.paid_calls import LogMeter, PaidCall, metered

settings = Settings(_env_file=None, session_secret="test-key", database_url="sqlite://")
create_app(settings)
create_app(settings)

async def call():
    async with metered(LogMeter(), PaidCall("greet", "anthropic", "test-model", Decimal("0.002"))):
        pass

asyncio.run(call())
logging.getLogger("app.api").warning("an app warning")
logging.getLogger("httpx").info("GET https://example.com/private")
"""

# The real server and its own logging, on a free port.
SERVED = """
import asyncio, sys
import uvicorn
from app.config import Settings
from app.main import create_app

settings = Settings(_env_file=None, session_secret="test-key", database_url="sqlite://")
server = uvicorn.Server(uvicorn.Config(create_app(settings), port=0, lifespan="off"))

async def main():
    serving = asyncio.create_task(server.serve())
    while not server.started:
        await asyncio.sleep(0.01)
    port = server.servers[0].sockets[0].getsockname()[1]
    reader, writer = await asyncio.open_connection("127.0.0.1", port)
    writer.write(f"GET {sys.argv[1]} HTTP/1.1\\r\\nHost: localhost\\r\\n".encode())
    for header in sys.argv[2:]:
        writer.write(f"{header}\\r\\n".encode())
    writer.write(b"\\r\\n")
    await reader.readline()
    writer.close()
    server.should_exit = True
    await serving

asyncio.run(main())
"""


@pytest.mark.parametrize(
    "setup",
    ["", "logging.basicConfig(level=logging.WARNING)"],
    ids=["as the server leaves it", "with logging set up by whoever runs the app"],
)
def test_a_started_app_shows_its_own_lines_once_and_no_library_chatter(setup: str) -> None:
    done = subprocess.run(
        [sys.executable, "-c", STARTED.format(setup=setup)],
        capture_output=True,
        text=True,
        check=True,
    )

    output = done.stdout + done.stderr
    assert output.count("Paid call greet (anthropic:test-model) answered: cost 0.002 USD") == 1
    assert output.count("an app warning") == 1
    assert "example.com" not in output


@pytest.mark.parametrize("path", ["/auth/callback", "/auth/%63allback", "//auth/callback/"])
def test_the_servers_access_log_leaves_out_every_query(path: str) -> None:
    """The query of `/auth/callback` holds a sign-in code (#260)."""
    done = subprocess.run(
        [sys.executable, "-c", SERVED, f"{path}?code=test-code&state=test-state"],
        capture_output=True,
        text=True,
        check=True,
    )

    output = done.stdout + done.stderr
    assert f'"GET {path} HTTP/1.1" 4' in output
    assert "test-code" not in output
    assert "test-state" not in output


def test_nor_does_the_servers_line_about_a_websocket_hold_the_query() -> None:
    upgrade = (
        "Connection: Upgrade",
        "Upgrade: websocket",
        "Sec-WebSocket-Version: 13",
        f"Sec-WebSocket-Key: {b64encode(bytes(16)).decode()}",
    )
    done = subprocess.run(
        [sys.executable, "-c", SERVED, "/auth/callback?code=test-code", *upgrade],
        capture_output=True,
        text=True,
        check=True,
    )

    output = done.stdout + done.stderr
    assert '"WebSocket /auth/callback" 403' in output
    assert "test-code" not in output
