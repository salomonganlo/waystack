"""JSON API: what the header of every page shows (#186, #225)."""

from datetime import date
from typing import Self

from fastapi import APIRouter
from pydantic import BaseModel, Field

from app.api.v1.dependencies import ApiRoadmaps
from app.models import Roadmap
from app.site_header import DeadlineChip, build_header
from app.web import Today

router = APIRouter(tags=["Session"])


class HeaderRoadmap(BaseModel):
    """The active roadmap, named by its goal."""

    id: int
    goal: str

    @classmethod
    def of(cls, roadmap: Roadmap) -> Self:
        assert roadmap.id is not None  # a stored roadmap
        return cls(id=roadmap.id, goal=roadmap.goal_text)


class HeaderDeadline(BaseModel):
    """How long the developer has left."""

    date: date
    weeks_left: int = Field(description="Whole weeks from today; 0 once it has passed.")
    on_track: bool | None = Field(
        description="Whether the active roadmap's path ends by its learning deadline, which"
        " `date` then is; null without an active roadmap: `date` is then the runway's end."
    )

    @classmethod
    def of(cls, chip: DeadlineChip) -> Self:
        return cls(date=chip.date, weeks_left=chip.weeks_left, on_track=chip.on_track)


class HeaderOut(BaseModel):
    """The header of the signed-in developer's pages."""

    display_name: str
    active_roadmap: HeaderRoadmap | None
    deadline: HeaderDeadline | None = Field(description="Null without a runway.")
    has_skills: bool = Field(description="Whether the skill map has something to show.")


@router.get("/header", operation_id="get_header")
def show_header(roadmaps: ApiRoadmaps, today: Today) -> HeaderOut:
    """The developer, their active roadmap and their deadline. Other changes can change it, so
    read it again after a write. Like reading the path, this first re-plans the active roadmap
    when the profile or the gap changed, so the two agree in whatever order they are read."""
    roadmaps.replan_active()
    header = build_header(roadmaps, today)
    return HeaderOut(
        display_name=header.developer.display_name,
        active_roadmap=HeaderRoadmap.of(header.active) if header.active else None,
        deadline=HeaderDeadline.of(header.chip) if header.chip else None,
        has_skills=header.has_skills,
    )
