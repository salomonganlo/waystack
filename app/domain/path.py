"""Planning core, path rules: gap → ordered steps. Pure: no I/O.

One step per gap item, in the gap's order: parents before children, then template
priority, then skills the developer added, then skill name. Nothing here reorders it.
"""

import math
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, fields
from datetime import date, timedelta
from enum import StrEnum

from app.domain.gap import CustomSkillRef, Gap, GapItem, SkillKey
from app.domain.profile import Level
from app.domain.resources import Resource, fallback_resources
from app.domain.skill_graph import SkillGraph


class StepStatus(StrEnum):
    PENDING = "pending"
    DONE = "done"
    DONE_SELF_REPORTED = "done_self_reported"


HOURS_PER_LEVEL = {
    Level.BEGINNER: 10,
    Level.INTERMEDIATE: 20,
    Level.ADVANCED: 40,
    Level.EXPERT: 60,
}
"""Hours to go from the level below to this one; no level at all counts as below Beginner."""


MAX_HOURS_PER_WEEK = 60
"""The most hours a week a roadmap accepts."""


def estimate_hours(current: Level | None, target: Level) -> int:
    """Hours for every level above `current` up to `target`."""
    start = -1 if current is None else current.rank
    return sum(
        hours for level, hours in HOURS_PER_LEVEL.items() if start < level.rank <= target.rank
    )


def weeks_for(hours: int, hours_per_week: int) -> int:
    """Whole weeks at the developer's pace, rounded up."""
    return math.ceil(hours / hours_per_week)


OBJECTIVES = {
    Level.BEGINNER: (
        "Explain the core ideas of {skill} and use its basic features at Beginner level."
    ),
    Level.INTERMEDIATE: (
        "Build and explain {skill} features at Intermediate level: common patterns,"
        " without step-by-step help."
    ),
    Level.ADVANCED: (
        "Build and explain {skill} features at Advanced level: design choices,"
        " trade-offs and debugging."
    ),
    Level.EXPERT: (
        "Build and explain {skill} features at Expert level: internals, performance"
        " and teaching others."
    ),
}
"""Learning objective template text, by target level."""

CHECKPOINTS = {
    Level.BEGINNER: (
        "Build a small project that uses {skill} to solve one simple task, and explain each part."
    ),
    Level.INTERMEDIATE: (
        "Build a small project that uses {skill} to implement one feature end to end, with tests."
    ),
    Level.ADVANCED: (
        "Build a small project that uses {skill} to handle a realistic edge case,"
        " and document the trade-offs."
    ),
    Level.EXPERT: (
        "Build a small project that uses {skill} to push it to its limits,"
        " and write a short guide for others."
    ),
}
"""Checkpoint template text, by target level."""

AI_HELP_NOTE = "AI help is allowed."
"""Ends every checkpoint, template or AI-written: the developer may use an AI assistant."""

AI_TIPS = {
    Level.BEGINNER: (
        "Ask your AI assistant to explain each concept in your own words first, then write"
        " the code yourself and have it review what you wrote."
    ),
    Level.INTERMEDIATE: (
        "Write your own attempt first, then ask your AI assistant to critique it and suggest"
        " tests; keep only what you can explain."
    ),
    Level.ADVANCED: (
        "Ask your AI assistant to argue against your design and to find edge cases;"
        " decide the trade-offs yourself."
    ),
    Level.EXPERT: (
        "Use your AI assistant as a sparring partner: have it challenge your internals and"
        " performance choices, then verify every claim yourself."
    ),
}
"""The fixed AI pairing tip, by target level: how to learn the step with an AI assistant
rather than skip it. Shown when the AI wrote no tip."""


@dataclass(frozen=True, slots=True)
class PlannedStep:
    """The work that closes one gap item, at its 1-based position in the path."""

    skill: SkillKey
    position: int
    current_level: Level | None
    target_level: Level
    objective: str
    checkpoint: str
    why_now: str
    resources: tuple[Resource, ...]
    hours: int
    weeks: int

    @property
    def shape(self) -> tuple[object, ...]:
        """Every field but the text and resources, which the AI may rewrite: what makes
        two planned steps the same step, so a field added later counts by default."""
        return tuple(
            getattr(self, field.name) for field in fields(self) if field.name not in AI_WRITTEN
        )


AI_WRITTEN = frozenset({"objective", "checkpoint", "why_now", "resources"})
"""The fields of a planned step that the AI enrichment may replace."""


def plan_path(
    gap: Gap,
    graph: SkillGraph,
    custom_names: Mapping[CustomSkillRef, str],
    *,
    hours_per_week: int,
) -> tuple[PlannedStep, ...]:
    """The steps that close `gap`, one per gap item, in the gap's order."""

    def name(skill: SkillKey) -> str:
        return custom_names[skill] if isinstance(skill, CustomSkillRef) else graph[skill].name

    top_priority = min((item.priority for item in gap.items), default=0)
    steps: list[PlannedStep] = []
    for position, item in enumerate(gap.items, start=1):
        skill_name = name(item.skill)
        hours = estimate_hours(item.current_level, item.target_level)
        steps.append(
            PlannedStep(
                skill=item.skill,
                position=position,
                current_level=item.current_level,
                target_level=item.target_level,
                objective=OBJECTIVES[item.target_level].format(skill=skill_name),
                checkpoint=f"{CHECKPOINTS[item.target_level]} {AI_HELP_NOTE}".format(
                    skill=skill_name
                ),
                why_now=_why_now(item, gap.items[position:], graph, name, top_priority),
                resources=fallback_resources(item.skill, skill_name),
                hours=hours,
                weeks=weeks_for(hours, hours_per_week),
            )
        )
    return tuple(steps)


def _why_now(
    item: GapItem,
    later: Sequence[GapItem],
    graph: SkillGraph,
    name: Callable[[SkillKey], str],
    top_priority: int,
) -> str:
    """The ordering reason: a foundation of a later step, added by the developer, or priority."""
    for other in later:
        if not isinstance(other.skill, CustomSkillRef) and any(
            ancestor.id == item.skill for ancestor in graph.ancestors(other.skill)
        ):
            return f"Needed before {name(other.skill)}"
    if item.added:
        return "Added by you"
    if item.priority == top_priority:
        return "Highest priority for your goal"
    return "Next by priority for your goal"


@dataclass(frozen=True, slots=True)
class Forecast:
    """When the remaining steps should be done, and whether that meets the target date
    (None when there is no target date)."""

    weeks: int
    finish_date: date
    on_track: bool | None


def forecast(
    remaining_hours: int, hours_per_week: int, today: date, target_date: date | None
) -> Forecast:
    """The expected finish date: today plus the remaining hours in whole weeks.

    The total is rounded up once, so it can be less than the sum of the steps' own weeks.
    """
    weeks = weeks_for(remaining_hours, hours_per_week)
    finish_date = today + timedelta(weeks=weeks)
    on_track = None if target_date is None else finish_date <= target_date
    return Forecast(weeks, finish_date, on_track)
