"""The MCP server on the developer's own machine: over stdio, without an account.

    python -m app.mcp [--profile NAME_OR_NUMBER]

It uses the local app's database, whether or not the app runs. Which profile it acts for is
looked up at each call, not at the start: an assistant shows the message of a failed call, but
says only "failed to connect" about a server that stopped.
"""

import argparse
import sys
from collections.abc import Sequence

from mcp.server import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from sqlalchemy import Engine
from sqlmodel import Session, col, select

from app.config import AppMode, Settings
from app.db import DatabaseUnavailable, create_db_engine
from app.domain.skill_graph import load_skill_graph
from app.error_reporting import init_error_reporting
from app.hosting import UnsafeConfiguration, check_startup
from app.logs import set_up_logs
from app.mcp.tools import create_server
from app.models import Developer


def find_profile(session: Session, wanted: str | None) -> Developer:
    """The profile `wanted` names, by its number or else its name (in any case); without it, the
    only one."""
    profiles = session.exec(select(Developer).order_by(col(Developer.id))).all()
    if not profiles:
        raise ToolError("Waystack has no profile yet: open the app and create one.")
    matches = profiles
    if wanted is not None:
        name = wanted.strip().casefold()
        matches = [p for p in profiles if str(p.id) == name] or [
            p for p in profiles if p.display_name.casefold() == name
        ]
    if len(matches) == 1:
        return matches[0]
    if wanted is None:
        problem = "Waystack has several profiles"
    elif matches:
        problem = f"Several Waystack profiles are called {wanted!r}"
    else:
        problem = f"No Waystack profile is called {wanted!r}"
    raise ToolError(
        f"{problem}. Add `--profile` with the number or the name of one to the command that"
        f" starts this MCP server: {_listed(matches or profiles)}."
    )


def _listed(profiles: Sequence[Developer]) -> str:
    return ", ".join(f"{profile.id} ({profile.display_name})" for profile in profiles)


def create_local_server(settings: Settings, engine: Engine, profile: str | None) -> MCPServer:
    """The server for one local profile: it may do all that the tools do."""
    return create_server(
        engine,
        load_skill_graph(settings.skill_graph_path),
        settings.limits,
        lambda session, _scope: find_profile(session, profile),
    )


def main() -> None:
    parser = argparse.ArgumentParser(prog="python -m app.mcp", description="Waystack over MCP")
    parser.add_argument("--profile", help="name or number of the profile, if there are several")
    profile: str | None = parser.parse_args().profile
    set_up_logs()  # to stderr: stdout carries the protocol
    settings = Settings()
    if settings.app_mode is AppMode.HOSTED:
        sys.exit("This serves a local profile without sign-in: APP_MODE must be local.")
    try:
        check_startup(settings)
        engine = create_db_engine(settings.database_url, settings.database_busy_timeout_seconds)
    except (UnsafeConfiguration, DatabaseUnavailable) as refused:
        sys.exit(str(refused))  # the message alone: a traceback would bury it
    init_error_reporting(settings)
    try:
        create_local_server(settings, engine, profile).run("stdio")
    finally:
        engine.dispose()
