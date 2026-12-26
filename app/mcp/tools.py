"""The tools an assistant can call: the answers of the JSON API, over the same logic.

    server = create_server(engine, graph, limits, find_developer)

`find_developer(session, scope)` says whom a call acts for, if it has the permission `scope`;
else it raises `ToolError`, whose message the assistant shows.
"""

from collections.abc import Callable, Generator
from contextlib import AbstractAsyncContextManager, contextmanager
from typing import Annotated, Any

from mcp.server import MCPServer
from mcp.server.auth.provider import TokenVerifier
from mcp.server.auth.settings import AuthSettings
from mcp.server.mcpserver.exceptions import ToolError
from mcp_types import ToolAnnotations
from pydantic import BaseModel, Field
from sqlalchemy import Engine
from sqlmodel import Session

from app.api.v1.goals import RoadmapOut
from app.api.v1.paths import GapOut, PathOut, StepOut, gap_out, path_out
from app.api.v1.profile import ProfileOut, profile_out
from app.api.v1.schemas import ProgressOut
from app.domain.limits import Limits
from app.domain.path import StepStatus
from app.domain.skill_graph import SkillGraph
from app.goals import roadmap_rows
from app.models import Developer, Roadmap
from app.roadmaps import Refusal, Roadmaps
from app.web import MAX_ROW_ID, get_today

READ = "waystack:read"
WRITE = "waystack:write"
SCOPES = (READ, WRITE)
WRITE_TOOLS = frozenset({"complete_step"})
"""The tools that need `WRITE`; `app/mcp/hosted.py` asks for it before the call reaches them."""

INSTRUCTIONS = """\
Waystack plans what a developer still has to learn for a goal. A roadmap is one goal; its gap is \
what is missing in their skill profile, and its learning path is the ordered steps that close it. \
Tools about a roadmap use the active one unless given a `roadmap_id` of `list_roadmaps`. \
Waystack's own AI does not run here: help with a step yourself, and call `complete_step` only \
when the developer says that the step is done."""

# A view may add the baseline skill or store a re-planned path, as opening the page does: nothing
# the developer decides changes, so assistants need not ask before each one.
_READS = ToolAnnotations(read_only_hint=True, open_world_hint=False)
_COMPLETES = ToolAnnotations(
    read_only_hint=False, destructive_hint=False, idempotent_hint=True, open_world_hint=False
)

type FindDeveloper = Callable[[Session, str], Developer]
type Lifespan = Callable[[MCPServer], AbstractAsyncContextManager[None]]

RoadmapId = Annotated[
    int | None,
    Field(ge=1, le=MAX_ROW_ID, description="From `list_roadmaps`; the active one if left out."),
]


class NextStepOut(BaseModel):
    """What to do next on a path."""

    step: StepOut | None = Field(description="None when every step is done.")
    progress: ProgressOut


def create_server(
    engine: Engine,
    graph: SkillGraph,
    limits: Limits,
    find_developer: FindDeveloper,
    *,
    auth: AuthSettings | None = None,
    token_verifier: TokenVerifier | None = None,
    lifespan: Lifespan | None = None,
) -> MCPServer:
    """The MCP server with its tools; the hosted one also checks tokens.

    The tools are plain functions, which the SDK runs in threads: the database session never
    waits on the event loop."""
    server = MCPServer(
        "waystack",
        title="Waystack",
        instructions=INSTRUCTIONS,
        log_level=None,  # `app/logs.py` sets the logs up
        auth=auth,
        token_verifier=token_verifier,
        lifespan=lifespan,
    )

    @contextmanager
    def acting(scope: str) -> Generator[Roadmaps]:
        """The roadmaps of whoever this call acts for."""
        with Session(engine) as session:
            yield Roadmaps(session, graph, find_developer(session, scope), limits)

    @server.tool(title="List roadmaps", annotations=_READS, meta=_needs(READ))
    def list_roadmaps() -> list[RoadmapOut]:
        """The developer's roadmaps, one for each goal, with the progress of each."""
        with acting(READ) as roadmaps:
            return [RoadmapOut.of(row) for row in roadmap_rows(roadmaps)]

    @server.tool(title="Read the skill profile", annotations=_READS, meta=_needs(READ))
    def get_skill_profile() -> ProfileOut:
        """The skills the developer has, with their level and years of experience."""
        with acting(READ) as roadmaps:
            return profile_out(roadmaps)

    @server.tool(title="Read the gap", annotations=_READS, meta=_needs(READ))
    def get_gap(roadmap_id: RoadmapId = None) -> GapOut:
        """The skills a roadmap's goal needs that the developer lacks or must improve, and those
        they already have."""
        with acting(READ) as roadmaps:
            return gap_out(roadmaps, _roadmap(roadmaps, roadmap_id))

    @server.tool(title="Read the learning path", annotations=_READS, meta=_needs(READ))
    def get_learning_path(roadmap_id: RoadmapId = None) -> PathOut:
        """All steps of a roadmap's learning path in order, what the last change of the path did,
        and when it should be finished. Texts marked `pending` are standard ones, until the
        developer opens the roadmap in Waystack."""
        with acting(READ) as roadmaps:
            return path_out(roadmaps, _roadmap(roadmaps, roadmap_id), get_today())

    @server.tool(title="Read the next step", annotations=_READS, meta=_needs(READ))
    def get_next_step(roadmap_id: RoadmapId = None) -> NextStepOut:
        """The first step of a roadmap's path that is not done, with the hands-on task that proves
        it. Use its `id` to complete it."""
        with acting(READ) as roadmaps:
            path = path_out(roadmaps, _roadmap(roadmaps, roadmap_id), get_today())
        step = next((step for step in path.steps if step.id == path.next_step_id), None)
        return NextStepOut(step=step, progress=path.progress)

    @server.tool(title="Complete a step", annotations=_COMPLETES, meta=_needs(WRITE))
    def complete_step(
        step_id: Annotated[
            int, Field(ge=1, le=MAX_ROW_ID, description="The `id` of a step of the current path.")
        ],
        roadmap_id: RoadmapId = None,
    ) -> PathOut:
        """Record that the developer says a step is done. It is always recorded as self-reported,
        never as reviewed: only Waystack's own evidence review does that. It raises the skill's
        level in the profile and cannot be undone here. The answer is the new path, whose steps
        have new IDs."""
        with acting(WRITE) as roadmaps:
            roadmap = _roadmap(roadmaps, roadmap_id)
            step = roadmaps.find_step(roadmap, step_id)
            if step is None:
                raise ToolError("This roadmap has no such step. Read its path for the step IDs.")
            # `complete` alone takes a step of the current path that is done as a success.
            refusal = roadmaps.can_complete(step) or roadmaps.complete(
                step, StepStatus.DONE_SELF_REPORTED
            )
            if refusal:
                raise _refused(refusal)
            return path_out(roadmaps, roadmap, get_today())

    return server


def _refused(refusal: Refusal) -> ToolError:
    match refusal:
        case Refusal.ALREADY_DONE:
            return ToolError("This step is done already. Nothing changed.")
        case Refusal.STALE_STEP:
            return ToolError(
                "This step is not in the current path any more. Nothing changed: read the path"
                " again, its steps have new IDs."
            )


def _needs(scope: str) -> dict[str, Any]:
    """The permission of a tool, where ChatGPT looks for it."""
    return {"securitySchemes": [{"type": "oauth2", "scopes": [scope]}]}


def _roadmap(roadmaps: Roadmaps, roadmap_id: int | None) -> Roadmap:
    """The developer's roadmap of that ID, or the active one."""
    if roadmap_id is None:
        roadmap = roadmaps.active()
        if roadmap is None:
            raise ToolError("No roadmap is active yet: choose a goal in Waystack first.")
    else:
        roadmap = roadmaps.find(roadmap_id)
        if roadmap is None:
            raise ToolError("No such roadmap. `list_roadmaps` has the IDs.")
    return roadmap
