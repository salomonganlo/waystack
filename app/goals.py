"""Goals: the answers a roadmap is made with, roadmaps made from goal templates and from
free-text goals, and the list of a developer's roadmaps.

The application logic that the pages and the JSON API share.
"""

from collections.abc import Iterable
from dataclasses import asdict, dataclass
from datetime import date, datetime
from typing import Annotated, cast

from pydantic import BaseModel, BeforeValidator, Field, ValidationInfo, field_validator
from sqlmodel import Session, col, select

from app.agent.graph import GoalPlan
from app.domain.domains import DOMAIN_ERROR, optional_domain
from app.domain.follow_ups import FollowUpAnswer
from app.domain.goal_templates import GoalTemplate
from app.domain.path import MAX_HOURS_PER_WEEK
from app.domain.product_needs import Purpose
from app.domain.profile import MAX_GOAL_TEXT, GoalSource, GoalType, LearningFormat
from app.domain.progress import Progress
from app.domain.skill_graph import skill_name_key
from app.llm.failures import AIResult
from app.models import Developer, PathVersion, Roadmap, RoadmapFollowUp, RoadmapTarget
from app.roadmaps import Roadmaps
from app.skill_profile import custom_skill_named


@dataclass(frozen=True, slots=True)
class RoadmapRow:
    """A roadmap as the "My roadmaps" list shows it: its latest version's progress, and
    when that version was made (None before the roadmap is first viewed)."""

    roadmap: Roadmap
    progress: Progress
    updated: datetime | None


class RoadmapAnswers(BaseModel):
    """The fixed questions asked when a roadmap is made; validate with `{"today": date}`
    as context, since a target date must lie in the future."""

    hours_per_week: Annotated[int, Field(ge=1, le=MAX_HOURS_PER_WEEK)]
    target_date: Annotated[date | None, BeforeValidator(lambda raw: raw or None)]
    preferred_format: LearningFormat
    target_domain: str | None = None
    purpose: Annotated[Purpose | None, BeforeValidator(lambda raw: raw or None)] = None

    @field_validator("target_domain", mode="before")
    @classmethod
    def a_domain_or_none(cls, raw: object) -> str | None:
        return optional_domain(str(raw or ""))

    @field_validator("target_date")
    @classmethod
    def in_the_future(cls, target_date: date | None, info: ValidationInfo) -> date | None:
        today = cast(dict[str, date], info.context)["today"]
        if target_date is not None and target_date <= today:
            raise ValueError("not in the future")
        return target_date


ANSWER_ERRORS = {
    "hours_per_week": f"Hours per week must be a whole number from 1 to {MAX_HOURS_PER_WEEK}.",
    "target_date": "The target date must be a date in the future.",
    "preferred_format": "Choose a preferred format: video, reading or hands-on.",
    "target_domain": DOMAIN_ERROR,
    "purpose": "Choose whether this new stack is for a job or to build something.",
}


GOAL_TEXT_ERROR = f"Describe your goal in 1 to {MAX_GOAL_TEXT} characters."
GOAL_TYPE_ERROR = "Choose a goal type: role, project or new stack."
PICK_A_TEMPLATE = "We could not turn your goal into skills: pick one of the goal templates."


def goal_error(text: str, goal_type: str) -> str | None:
    """Why a free-text goal (its whitespace collapsed) is refused, or None."""
    if not text or len(text) > MAX_GOAL_TEXT or "\x00" in text:  # Postgres stores no NUL
        return GOAL_TEXT_ERROR
    if goal_type not in GoalType:
        return GOAL_TYPE_ERROR
    return None


@dataclass(frozen=True, slots=True)
class FreeTextGoal:
    """A valid free-text goal with its answers, ready for the planner."""

    text: str
    kind: GoalType
    answers: RoadmapAnswers
    follow_ups: tuple[FollowUpAnswer, ...] = ()


def template_roadmap(session: Session, developer: Developer, template_id: str) -> Roadmap | None:
    """The developer's roadmap made from this goal template, if any: choosing the template
    again reopens it, with its own answers, instead of making a duplicate."""
    return session.exec(
        select(Roadmap).where(
            col(Roadmap.developer_id) == developer.id,
            col(Roadmap.template_id) == template_id,
            col(Roadmap.goal_source) == GoalSource.TEMPLATE,
        )
    ).first()


def new_template_roadmap(
    developer: Developer,
    template: GoalTemplate,
    answers: RoadmapAnswers,
    follow_ups: Iterable[FollowUpAnswer] = (),
) -> Roadmap:
    """A roadmap for this goal template, not stored yet: `Roadmaps.activate` stores it, and
    raises `IntegrityError` when a concurrent request made this template's roadmap first."""
    assert developer.id is not None  # a stored developer
    return Roadmap(
        developer_id=developer.id,
        goal_type=template.goal_type,
        goal_text=template.name,
        template_id=template.id,
        **answers.model_dump(),
        targets=[RoadmapTarget(**asdict(target)) for target in template.targets],
        follow_ups=RoadmapFollowUp.storing(follow_ups),
    )


def new_free_text_roadmap(
    roadmaps: Roadmaps, goal: FreeTextGoal, result: AIResult[GoalPlan | None]
) -> Roadmap | None:
    """A roadmap for the planned free-text goal, not stored yet: `Roadmaps.activate` stores
    it. None when nothing matched the goal: the developer must pick a goal template
    (`PICK_A_TEMPLATE`)."""
    plan, developer = result.value, roadmaps.developer
    if plan is None:
        return None
    assert developer.id is not None  # a stored developer
    answers = goal.answers
    if goal.kind is not GoalType.NEW_STACK:  # only a new stack asks "for a job, or to build?"
        answers = answers.model_copy(update={"purpose": None})
    return Roadmap(
        developer_id=developer.id,
        goal_type=goal.kind,
        goal_text=goal.text,
        template_id=plan.template.id if plan.template else None,
        goal_source=GoalSource.AI if result.ai_available else GoalSource.FALLBACK,
        ai_unavailable_reason=result.reason,
        **answers.model_dump(),
        targets=_roadmap_targets(roadmaps, plan),
        follow_ups=RoadmapFollowUp.storing(goal.follow_ups),
    )


def _roadmap_targets(roadmaps: Roadmaps, plan: GoalPlan) -> list[RoadmapTarget]:
    """A graph skill target as is; a custom skill by its stored row, created if new. New rows
    are made in one order, by name: on Postgres, two goals of one developer naming the same
    new skills in opposite orders would each wait for the other."""
    names = {target.skill for target in plan.targets if isinstance(target.skill, str)}
    custom_ids = {
        name: custom_skill_named(roadmaps.session, roadmaps.developer, roadmaps.graph, name).id
        for name in sorted(names, key=skill_name_key)
    }
    return [
        RoadmapTarget(skill_id=target.skill, level=target.level, priority=target.priority)
        if isinstance(target.skill, int)
        else RoadmapTarget(
            custom_skill_id=custom_ids[target.skill], level=target.level, priority=target.priority
        )
        for target in plan.targets
    ]


def roadmap_rows(roadmaps: Roadmaps) -> list[RoadmapRow]:
    """The developer's roadmaps, the latest updated first. The active one is re-planned first
    when the profile or the gap changed, as for the header; the others show as they were last
    planned. Path version ids grow with time, so the latest version with the
    highest id is the latest update; a roadmap never planned counts as its creation."""
    roadmaps.replan_active()
    stored = roadmaps.session.exec(
        select(Roadmap).where(Roadmap.developer_id == roadmaps.developer.id)
    ).all()
    planned = [(roadmap, roadmaps.latest_version(roadmap)) for roadmap in stored]

    def updated_order(pair: tuple[Roadmap, PathVersion | None]) -> tuple[int, int]:
        roadmap, latest = pair
        return (latest.id or 0) if latest else 0, roadmap.id or 0

    return [_row(*pair) for pair in sorted(planned, key=updated_order, reverse=True)]


def roadmap_row(roadmaps: Roadmaps, roadmap: Roadmap) -> RoadmapRow:
    """One roadmap as the list shows it."""
    return _row(roadmap, roadmaps.latest_version(roadmap))


def _row(roadmap: Roadmap, latest: PathVersion | None) -> RoadmapRow:
    if latest is None:
        return RoadmapRow(roadmap, Progress.of(()), None)
    return RoadmapRow(roadmap, Progress.of(latest.steps), latest.created_at)
