"""The MCP server on the developer's own machine (#302), as Claude Code uses it: a process of its
own, which the SDK's client starts and talks to over stdio."""

import asyncio
import subprocess
import sys
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

import pytest
from mcp import Client, StdioServerParameters
from mcp_types import CallToolResult, TextContent
from sqlmodel import Session, col, select

from app.config import PROJECT_ROOT, Settings
from app.domain.path import StepStatus
from app.mcp.local import find_profile
from app.models import LedgerEntry, PathVersion
from tests.conftest import CsrfTestClient
from tests.two_developers import engine_of

PROFILE = {"display_name": "Ada Example", "email": "ada@example.com"}


def environment(settings: Settings, **more: str) -> dict[str, str]:
    """Not the developer's own: its working folder has no env file either."""
    return {
        "PYTHONPATH": str(PROJECT_ROOT),
        "DATABASE_URL": settings.database_url,
        "ANTHROPIC_API_KEY": "test-key",  # which it must not use
        "TAVILY_API_KEY": "test-key",
        **more,
    }


def talk[T](
    settings: Settings,
    folder: Path,
    conversation: Callable[[Client], Awaitable[T]],
    *arguments: str,
) -> T:
    server = StdioServerParameters(
        command=sys.executable,
        args=["-m", "app.mcp", *arguments],
        env=environment(settings),
        cwd=folder,
    )

    async def run() -> T:
        async with asyncio.timeout(60), Client(server) as client:
            return await conversation(client)

    return asyncio.run(run())


def error_of(result: CallToolResult) -> str:
    assert result.is_error
    (content,) = result.content
    assert isinstance(content, TextContent)
    return content.text


def test_an_assistant_reads_everything_and_completes_a_step(
    client: CsrfTestClient, settings: Settings, tmp_path: Path
) -> None:
    client.post("/developers", data=PROFILE)
    client.post("/profile/skills", data={"skill_id": "75", "level": "Advanced", "years": "3"})
    client.post("/roadmaps", data={"template_id": "python-backend"})

    async def conversation(assistant: Client) -> dict[str, Any]:
        async def ask(tool: str, **arguments: Any) -> Any:
            result = await assistant.call_tool(tool, arguments)
            assert not result.is_error, result.content
            return result.structured_content

        answers = {
            tool: await ask(tool)
            for tool in (
                "list_roadmaps",
                "get_skill_profile",
                "get_gap",
                "get_learning_path",
                "get_next_step",
            )
        }
        step = answers["get_next_step"]["step"]["id"]
        answers["complete_step"] = await ask("complete_step", step_id=step)
        answers["afterwards"] = await ask("get_next_step")
        return answers

    said = talk(settings, tmp_path, conversation)

    (roadmap,) = said["list_roadmaps"]["result"]
    assert (roadmap["goal"], roadmap["is_active"]) == ("Python backend", True)
    profile = said["get_skill_profile"]
    assert profile["display_name"] == "Ada Example"
    assert [(s["skill"]["skill_id"], s["level"]) for s in profile["skills"]] == [(75, "Advanced")]
    path, next_step = said["get_learning_path"], said["get_next_step"]["step"]
    assert said["get_gap"]["items"]
    assert next_step == path["steps"][0]

    done = said["complete_step"]
    assert done["progress"]["done"] == 1
    assert done["steps"][0]["status"] == StepStatus.DONE_SELF_REPORTED
    assert said["afterwards"]["step"]["skill"] == path["steps"][1]["skill"]
    with Session(engine_of(client)) as session:  # the app sees it, and nothing was paid
        latest = session.exec(select(PathVersion).order_by(col(PathVersion.number).desc())).first()
        assert latest is not None
        assert latest.steps[0].status is StepStatus.DONE_SELF_REPORTED
        assert session.exec(select(LedgerEntry)).all() == []


def test_a_profile_is_named_when_there_are_several(
    client: CsrfTestClient, settings: Settings, tmp_path: Path
) -> None:
    async def profile(assistant: Client) -> CallToolResult:
        return await assistant.call_tool("get_skill_profile", {})

    assert "open the app and create one" in error_of(talk(settings, tmp_path, profile))

    client.post("/developers", data=PROFILE)
    client.post("/developers", data={"display_name": "Bo Example", "email": "bo@example.com"})

    unnamed = error_of(talk(settings, tmp_path, profile))
    assert "Waystack has several profiles" in unnamed
    assert "`--profile`" in unnamed
    assert "1 (Ada Example), 2 (Bo Example)" in unnamed
    assert "@example.com" not in unnamed
    unknown = error_of(talk(settings, tmp_path, profile, "--profile", "Cy"))
    assert "No Waystack profile is called 'Cy'" in unknown
    for named in ("bo example", "2"):
        chosen = talk(settings, tmp_path, profile, "--profile", named).structured_content
        assert chosen is not None and chosen["display_name"] == "Bo Example"


def test_a_number_means_the_profile_of_that_number_before_a_name(client: CsrfTestClient) -> None:
    for name in ("2", "Bo Example", "7"):
        client.post("/developers", data={"display_name": name, "email": f"p{name[0]}@example.com"})

    with Session(engine_of(client)) as session:
        assert find_profile(session, "2").display_name == "Bo Example"
        assert find_profile(session, "7").id == 3  # no profile has that number


def test_without_a_goal_the_assistant_hears_what_to_do(
    client: CsrfTestClient, settings: Settings, tmp_path: Path
) -> None:
    client.post("/developers", data=PROFILE)

    async def gap(assistant: Client) -> CallToolResult:
        return await assistant.call_tool("get_gap", {})

    assert "choose a goal in Waystack first" in error_of(talk(settings, tmp_path, gap))


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        ({"APP_MODE": "hosted"}, "APP_MODE must be local"),
        ({"MCP_PUBLIC_URL": "https://api.example.com/mcp"}, "MCP_PUBLIC_URL is only for"),
    ],
)
def test_it_never_serves_the_hosted_site(
    settings: Settings, tmp_path: Path, changes: dict[str, str], message: str
) -> None:
    """There, everyone's data would be open without signing in."""
    ended = subprocess.run(
        [sys.executable, "-m", "app.mcp"],
        env=environment(settings, **changes),
        cwd=tmp_path,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )

    assert ended.returncode == 1
    assert message in ended.stderr
    assert "Traceback" not in ended.stderr
    assert ended.stdout == ""
