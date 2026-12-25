"""What a started app writes to its log. In a process of its own: pytest sets up logging too."""

import subprocess
import sys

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
