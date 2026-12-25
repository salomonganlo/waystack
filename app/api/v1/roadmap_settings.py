"""JSON API: what a developer sets on one roadmap, its target domain and its buffer."""

from datetime import date

from fastapi import APIRouter
from pydantic import BaseModel, Field

from app.api.v1.dependencies import ApiRoadmaps, OwnRoadmap
from app.api.v1.goals import RoadmapOut
from app.api.v1.problems import NOT_FOUND, WRITE_PROBLEMS, checked, problem_responses
from app.api.v1.schemas import RequestModel
from app.domain.domains import MAX_DOMAIN_NAME
from app.domain.runway import MAX_BUFFER_WEEKS
from app.goals import roadmap_row
from app.models import Roadmap
from app.roadmap_page import roadmap_deadline
from app.roadmap_settings import set_buffer, set_target_domain
from app.roadmaps import Roadmaps
from app.web import Today

router = APIRouter(
    prefix="/roadmaps/{roadmap_id}",
    tags=["Goals and roadmaps"],
    responses=problem_responses(NOT_FOUND),
)


class TargetDomain(RequestModel):
    """The industry a roadmap aims at."""

    target_domain: str | None = Field(
        description=f"1 to {MAX_DOMAIN_NAME} characters; null for none.", examples=["fintech"]
    )


@router.put(
    "/target-domain",
    operation_id="set_target_domain",
    responses=problem_responses(*WRITE_PROBLEMS),
)
def change_target_domain(
    roadmaps: ApiRoadmaps, roadmap: OwnRoadmap, domain: TargetDomain
) -> RoadmapOut:
    """Set, change or clear the target domain. The path stays; the market then
    `needs_refresh`."""
    checked(
        "body.target_domain",
        lambda text: set_target_domain(roadmaps, roadmap, text),
        domain.target_domain or "",
    )
    return RoadmapOut.of(roadmap_row(roadmaps, roadmap))


class Buffer(RequestModel):
    """The weeks kept free before the runway's end."""

    weeks: int = Field(strict=True, ge=0, le=MAX_BUFFER_WEEKS, examples=[8])


class BufferOut(BaseModel):
    """The weeks kept free between the end of the learning and the runway's end."""

    weeks: int
    is_default: bool = Field(description="The usual buffer of such a goal, not the developer's.")
    kind: str = Field(description="What it is for.", examples=["job-search", "launch"])
    learning_deadline: date | None = Field(
        description="The runway's end minus the buffer; without a runway, the target date."
    )


def _buffer_out(roadmaps: Roadmaps, roadmap: Roadmap, today: date) -> BufferOut:
    deadline = roadmap_deadline(roadmaps.developer, roadmap, (), today)
    return BufferOut(
        weeks=deadline.buffer_weeks,
        is_default=deadline.buffer_is_guess,
        kind=deadline.buffer_kind,
        learning_deadline=deadline.date,
    )


@router.get("/buffer", operation_id="get_buffer")
def get_buffer(roadmaps: ApiRoadmaps, roadmap: OwnRoadmap, today: Today) -> BufferOut:
    """The roadmap's buffer, and the learning deadline it gives."""
    return _buffer_out(roadmaps, roadmap, today)


@router.put("/buffer", operation_id="set_buffer", responses=problem_responses(*WRITE_PROBLEMS))
def change_buffer(
    roadmaps: ApiRoadmaps, roadmap: OwnRoadmap, today: Today, buffer: Buffer
) -> BufferOut:
    """Set the roadmap's own buffer."""
    set_buffer(roadmaps, roadmap, buffer.weeks)
    return _buffer_out(roadmaps, roadmap, today)
