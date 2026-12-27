"""JSON API: a roadmap's gap, its learning path, and progress along it.

Reading a path, like opening its page, first re-plans it when the profile or the gap
changed, which may store a new path version.
"""

from collections.abc import Callable
from datetime import date
from typing import Self

from fastapi import APIRouter
from pydantic import BaseModel, Field

from app.api.v1.dependencies import ApiRoadmaps, OwnRoadmap
from app.api.v1.problems import (
    NOT_FOUND,
    STALE_STEP,
    STEP_ALREADY_DONE,
    WRITE_PROBLEMS,
    ProblemError,
    problem_responses,
)
from app.api.v1.schemas import ProgressOut, SkillRef, TargetSkillOut
from app.domain.enrichment import EnrichmentState, TextSource
from app.domain.gap import AdjustmentKind, GapItem, GapKind, SkillKey
from app.domain.path import StepStatus
from app.domain.profile import Level
from app.domain.progress import Progress, next_step
from app.domain.replan import ChangeKind
from app.models import PathVersion, Roadmap, Step
from app.roadmap_page import (
    AdjustmentRow,
    ChangeRow,
    adjustment_rows,
    ai_notice,
    attempts_used_up,
    change_rows,
    path_forecast,
    roadmap_deadline,
)
from app.roadmaps import Refusal, Roadmaps
from app.utc import UtcDatetime
from app.web import RowId, Today

router = APIRouter(prefix="/roadmaps/{roadmap_id}", responses=problem_responses(NOT_FOUND))

type Label = Callable[[SkillKey], str]


class GapItemOut(BaseModel):
    """A skill the goal requires, against the developer's level."""

    skill: SkillRef
    kind: GapKind = Field(description="`missing`, or `level up` for a skill already known.")
    current_level: Level | None = Field(description="None when the skill is not in the profile.")
    target_level: Level
    implied: bool = Field(description="Required only as the parent of another skill.")
    added: bool = Field(description="Added by the developer, not by the goal.")
    mandatory: bool = Field(description="Part of every gap: it cannot be excluded.")

    @classmethod
    def of(cls, item: GapItem, label: Label) -> Self:
        return cls(
            skill=SkillRef.of(item.skill, label),
            kind=item.kind,
            current_level=item.current_level,
            target_level=item.target_level,
            implied=item.implied,
            added=item.added,
            mandatory=item.mandatory,
        )


class GapAdjustmentOut(BaseModel):
    """The developer's own change to the gap."""

    id: int
    kind: AdjustmentKind
    skill: SkillRef
    level: Level | None = Field(description="The target level asked for; none for an exclusion.")
    capped: bool = Field(
        description="An addition of a mandatory skill above Beginner: it counts at Beginner."
    )

    @classmethod
    def of(cls, row: AdjustmentRow, label: Label) -> Self:
        adjustment = row.adjustment
        assert adjustment.id is not None  # a stored adjustment
        return cls(
            id=adjustment.id,
            kind=adjustment.kind,
            skill=SkillRef.of(adjustment.skill, label),
            level=adjustment.level,
            capped=row.capped,
        )


class GapOut(BaseModel):
    """What stands between the skill profile and the goal."""

    items: list[GapItemOut] = Field(description="Still to learn, in the order of the path.")
    covered: list[GapItemOut] = Field(description="Required, and already at the target level.")
    excluded: list[SkillRef] = Field(description="Left out by the developer.")
    adjustments: list[GapAdjustmentOut] = Field(
        description="The developer's latest change to each skill."
    )
    targets: list[TargetSkillOut] = Field(
        description="What the goal itself asks for, whatever the developer knows or changed."
    )


class ResourceOut(BaseModel):
    """A link to learning material."""

    title: str
    url: str


class StepOut(BaseModel):
    """The work that closes one gap item."""

    id: int = Field(description="Each path version has step IDs of its own.")
    position: int = Field(description="1 for the first step.")
    skill: SkillRef
    status: StepStatus
    current_level: Level | None
    target_level: Level
    objective: str
    checkpoint: str = Field(description="The hands-on task that proves the step is done.")
    why_now: str
    ai_pairing_tip: str
    resources: list[ResourceOut]
    estimate_hours: int
    estimate_weeks: int
    text_source: TextSource = Field(
        description="Who wrote the text: `pending` (a template, until the AI is asked), `ai`,"
        " or `fallback` (a template, because the AI failed)."
    )
    resources_source: TextSource = Field(description="The same, for the resources.")

    @classmethod
    def of(cls, step: Step, label: Label) -> Self:
        assert step.id is not None  # a stored step
        return cls(
            id=step.id,
            position=step.position,
            skill=SkillRef.of(step.skill, label),
            status=step.status,
            current_level=step.current_level,
            target_level=step.target_level,
            objective=step.objective,
            checkpoint=step.checkpoint,
            why_now=step.why_now,
            ai_pairing_tip=step.pairing_tip,
            resources=[ResourceOut(**resource) for resource in step.resources],
            estimate_hours=step.estimate_hours,
            estimate_weeks=step.estimate_weeks,
            text_source=step.text_source,
            resources_source=step.resources_source,
        )


class ChangeOut(BaseModel):
    """What a re-plan did to one step, and why."""

    skill: SkillRef
    kind: ChangeKind
    target_level: Level
    reason: str = Field(
        description="In words, to show as they are.", examples=["still needed for your goal"]
    )

    @classmethod
    def of(cls, row: ChangeRow, label: Label) -> Self:
        return cls(
            skill=SkillRef.of(row.change.skill, label),
            kind=row.change.kind,
            target_level=row.change.target_level,
            reason=row.reason,
        )


class PathVersionOut(BaseModel):
    """One version of a roadmap's learning path."""

    version: int = Field(description="1 for the first; each re-plan makes the next.")
    created_at: UtcDatetime
    progress: ProgressOut
    steps: list[StepOut]
    changes: list[ChangeOut] = Field(
        description="What changed since the version before; empty for version 1."
    )
    summary: str | None = Field(
        description="The AI's words for `changes`; none until, and unless, it writes them."
    )


class ForecastOut(BaseModel):
    """When the steps still to do should be done, at the roadmap's hours a week."""

    weeks: int
    finish_date: date
    on_track: bool | None = Field(description="None without a learning deadline.")


class AiUnavailable(BaseModel):
    """An AI call failed, so a fixed fallback answered in its place."""

    reason: str | None = Field(description="Why, in words fit to show, when known.")


class PathOut(PathVersionOut):
    """A roadmap's current learning path."""

    next_step_id: int | None = Field(description="What to do next; none when all is done.")
    learning_deadline: date | None
    forecast: ForecastOut
    ai_unavailable: AiUnavailable | None = Field(
        description="Set when the goal or a part of the path is a fixed fallback: show it."
    )
    enrichment: EnrichmentState = Field(
        description="Whether the AI can still write a part of this path version: `open` (ask"
        " with `POST .../path/enrichment`), `running` (a request is at it, or at an earlier"
        " version whose text this one takes over: read the path again in a moment), `used up`"
        " (no attempt is left, so the standard text stays until the path changes) or `done`."
    )


@router.get("/gap", operation_id="get_gap", tags=["Gap analysis"])
def get_gap(roadmaps: ApiRoadmaps, roadmap: OwnRoadmap) -> GapOut:
    """The gap as it is now: the goal against the profile, after the developer's changes."""
    return gap_out(roadmaps, roadmap)


def gap_out(roadmaps: Roadmaps, roadmap: Roadmap) -> GapOut:
    """The roadmap's gap now, as the API answers it."""
    adjustments = roadmaps.adjustments(roadmap)
    gap = roadmaps.gap(roadmap, adjustments)
    label = roadmaps.labeller(
        [
            *(item.skill for item in (*gap.items, *gap.covered)),
            *gap.excluded,
            *(adjustment.skill for adjustment in adjustments),
            *(target.skill for target in roadmap.targets),
        ]
    )
    return GapOut(
        items=[GapItemOut.of(item, label) for item in gap.items],
        covered=[GapItemOut.of(item, label) for item in gap.covered],
        excluded=[SkillRef.of(skill, label) for skill in gap.excluded],
        adjustments=[
            GapAdjustmentOut.of(row, label) for row in adjustment_rows(adjustments, gap, label)
        ],
        targets=[
            TargetSkillOut(skill=SkillRef.of(target.skill, label), level=target.level)
            for target in roadmap.targets
        ],
    )


def _version_out(roadmaps: Roadmaps, version: PathVersion) -> PathVersionOut:
    label = roadmaps.labeller(
        [*(step.skill for step in version.steps), *(change.skill for change in version.changes)]
    )
    return PathVersionOut(
        version=version.number,
        created_at=version.created_at,
        progress=ProgressOut.of(Progress.of(version.steps)),
        steps=[StepOut.of(step, label) for step in version.steps],
        changes=[ChangeOut.of(row, label) for row in change_rows(version, roadmaps.graph, label)],
        summary=version.summary,
    )


def path_out(roadmaps: Roadmaps, roadmap: Roadmap, today: date) -> PathOut:
    """The current path, re-planned first if the profile or the gap changed."""
    version = roadmaps.current_path(roadmap)
    upcoming = next_step(version.steps)
    deadline = roadmap_deadline(roadmaps.developer, roadmap, version.steps, today).date
    forecast = path_forecast(roadmap, version.steps, today, deadline)
    enrichment = roadmaps.enrichment_state(version)
    stays = attempts_used_up(version) if enrichment is EnrichmentState.USED_UP else None
    notice = ai_notice(roadmap, version, None, stays)
    return PathOut(
        **dict(_version_out(roadmaps, version)),
        next_step_id=upcoming.id if upcoming else None,
        learning_deadline=deadline,
        forecast=ForecastOut(
            weeks=forecast.weeks, finish_date=forecast.finish_date, on_track=forecast.on_track
        ),
        ai_unavailable=AiUnavailable(reason=notice.reason) if notice else None,
        enrichment=enrichment,
    )


@router.get("/path", operation_id="get_path", tags=["Learning path"])
def get_path(roadmaps: ApiRoadmaps, roadmap: OwnRoadmap, today: Today) -> PathOut:
    """The current learning path: its steps, what comes next, and what the last re-plan
    changed. It is re-planned first when the profile or the gap changed."""
    return path_out(roadmaps, roadmap, today)


@router.get("/path/versions/{number}", operation_id="get_path_version", tags=["Learning path"])
def get_path_version(roadmaps: ApiRoadmaps, roadmap: OwnRoadmap, number: RowId) -> PathVersionOut:
    """One version of the path, as it was: its steps, their status then, and its changes."""
    version = roadmaps.version(roadmap, number)
    if version is None:
        raise ProblemError(NOT_FOUND, "No such path version.")
    return _version_out(roadmaps, version)


def own_step(roadmaps: Roadmaps, roadmap: Roadmap, step_id: int) -> Step:
    """A step of one of the roadmap's path versions; any other ID is not found."""
    step = roadmaps.find_step(roadmap, step_id)
    if step is None:
        raise ProblemError(NOT_FOUND, "No such step.")
    return step


@router.post(
    "/steps/{step_id}/completion",
    operation_id="complete_step",
    tags=["Progress"],
    responses=problem_responses(*WRITE_PROBLEMS, STEP_ALREADY_DONE, STALE_STEP),
)
def complete_step(
    roadmaps: ApiRoadmaps, roadmap: OwnRoadmap, today: Today, step_id: RowId
) -> PathOut:
    """Self-report a step of the current path as done. It raises the skill's level in the
    profile and re-plans; the answer is the new path, with new step IDs."""
    step = own_step(roadmaps, roadmap, step_id)
    if refusal := roadmaps.complete(step, StepStatus.DONE_SELF_REPORTED):
        raise refused_step(refusal, "Nothing changed: read the path again.")
    return path_out(roadmaps, roadmap, today)


def refused_step(refusal: Refusal, detail: str) -> ProblemError:
    """The problem of a step that cannot be completed now."""
    match refusal:
        case Refusal.ALREADY_DONE:
            return ProblemError(STEP_ALREADY_DONE, detail)
        case Refusal.STALE_STEP:
            return ProblemError(STALE_STEP, detail)
