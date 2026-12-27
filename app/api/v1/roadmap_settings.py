"""JSON API: what a developer sets on one roadmap, its target domain and its buffer, and the
learning deadline that follows."""

from datetime import date
from typing import Self

from fastapi import APIRouter
from pydantic import BaseModel, Field

from app.api.v1.dependencies import ApiRoadmaps, OwnRoadmap
from app.api.v1.goals import RoadmapOut
from app.api.v1.problems import NOT_FOUND, WRITE_PROBLEMS, checked, problem_responses
from app.api.v1.profile_settings import RunwayOut
from app.api.v1.schemas import RequestModel
from app.domain.domains import MAX_DOMAIN_NAME
from app.domain.runway import MAX_BUFFER_WEEKS
from app.goals import roadmap_row
from app.models import Roadmap
from app.roadmap_page import Deadline, roadmap_deadline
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

    @classmethod
    def of(cls, deadline: Deadline) -> Self:
        return cls(
            weeks=deadline.buffer_weeks,
            is_default=deadline.buffer_is_guess,
            kind=deadline.buffer_kind,
            learning_deadline=deadline.date,
        )


def _buffer_out(roadmaps: Roadmaps, roadmap: Roadmap, today: date) -> BufferOut:
    return BufferOut.of(roadmap_deadline(roadmaps.developer, roadmap, (), today))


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


class ShortfallOut(BaseModel):
    """What would make the path fit before its learning deadline."""

    hours_per_week: int | None = Field(description="Enough hours; none when no number is.")
    lower_level_fits: bool = Field(description="One target level less on the late steps would do.")


class DeadlineOut(BaseModel):
    """A roadmap's learning deadline and how its current path stands against it."""

    learning_deadline: date | None = Field(
        description="The runway's end minus the buffer; without a runway, the target date."
    )
    runway: RunwayOut | None = Field(description="None when none is set.")
    buffer: BufferOut | None = Field(description="None without a runway: nothing to subtract from.")
    learning_over: bool = Field(description="Only the buffer is left of the runway.")
    late_step_ids: list[int] = Field(
        description="The steps of the current path that end after the runway's learning deadline,"
        " in order."
    )
    shortfall: ShortfallOut | None = Field(description="None when no step is late.")


@router.get("/deadline", operation_id="get_deadline")
def get_deadline(roadmaps: ApiRoadmaps, roadmap: OwnRoadmap, today: Today) -> DeadlineOut:
    """The learning deadline, and which steps end after it. The path is re-planned first when
    the profile or the gap changed, so the step IDs are those of `GET .../path`."""
    # Not a part of the path: assistants read that, and the runway is not for them (D28).
    steps = roadmaps.current_path(roadmap).steps
    deadline = roadmap_deadline(roadmaps.developer, roadmap, steps, today)
    shortfall = deadline.line.shortfall
    return DeadlineOut(
        learning_deadline=deadline.date,
        runway=RunwayOut.of(deadline.runway) if deadline.runway else None,
        buffer=BufferOut.of(deadline) if deadline.uses_runway else None,
        learning_over=deadline.learning_over,
        late_step_ids=[
            step.id for step in steps if step.id is not None and step.id in deadline.late_step_ids
        ],
        shortfall=ShortfallOut(
            hours_per_week=shortfall.hours_per_week, lower_level_fits=shortfall.lower_level_fits
        )
        if shortfall
        else None,
    )
