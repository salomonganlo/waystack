"""JSON API: goal templates, and the roadmaps made from them."""

from collections.abc import Callable
from datetime import date
from typing import Self

from fastapi import APIRouter, Response, status
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from sqlalchemy.exc import IntegrityError

from app.api.v1.dependencies import ApiRoadmaps, OwnRoadmap
from app.api.v1.problems import (
    API_PREFIX,
    INVALID_REQUEST,
    NOT_FOUND,
    ROADMAPS_CHANGED,
    WRITE_PROBLEMS,
    FieldError,
    ProblemError,
    invalid,
    problem_responses,
)
from app.api.v1.schemas import ProgressOut, RequestModel, SkillRef, TargetSkillOut
from app.domain.domains import DOMAINS, MAX_DOMAIN_NAME
from app.domain.follow_ups import (
    MAX_QUESTION_LENGTH,
    MAX_QUESTIONS,
    FollowUpAnswer,
    answered,
)
from app.domain.gap import SkillKey
from app.domain.goal_templates import GoalTemplate
from app.domain.path import MAX_HOURS_PER_WEEK
from app.domain.product_needs import PrioritySource, Purpose
from app.domain.profile import GoalSource, GoalType, LearningFormat
from app.goals import (
    ANSWER_ERRORS,
    RoadmapAnswers,
    RoadmapRow,
    new_template_roadmap,
    roadmap_row,
    roadmap_rows,
    template_roadmap,
)
from app.models import DEFAULT_HOURS_PER_WEEK, Roadmap
from app.roadmaps import Roadmaps
from app.utc import UtcDatetime
from app.web import GoalTemplates, Today

router = APIRouter(tags=["Goals and roadmaps"])


class GoalTemplateOut(BaseModel):
    """A ready-made goal."""

    id: str = Field(examples=["python-backend"])
    name: str = Field(examples=["Python backend"])
    goal_type: GoalType
    targets: list[TargetSkillOut]

    @classmethod
    def of(cls, template: GoalTemplate, label: Callable[[SkillKey], str]) -> Self:
        return cls(
            id=template.id,
            name=template.name,
            goal_type=template.goal_type,
            targets=[
                TargetSkillOut(skill=SkillRef.of(target.skill_id, label), level=target.level)
                for target in template.targets
            ],
        )


class FollowUpIn(RequestModel):
    """The answer to one follow-up question of `POST /api/v1/goal-questions`."""

    question: str = Field(min_length=1, max_length=MAX_QUESTION_LENGTH)
    answer: str = Field(
        max_length=MAX_QUESTION_LENGTH, description="Blank when the question was skipped."
    )


class LearningAnswers(RequestModel):
    """How the developer wants to learn: the questions every new roadmap answers."""

    hours_per_week: int = Field(
        default=DEFAULT_HOURS_PER_WEEK, strict=True, ge=1, le=MAX_HOURS_PER_WEEK
    )
    target_date: date | None = Field(default=None, description="A date in the future, if any.")
    preferred_format: LearningFormat = LearningFormat.HANDS_ON
    target_domain: str | None = Field(
        default=None, description=f"The industry aimed at, in 1 to {MAX_DOMAIN_NAME} characters."
    )
    follow_ups: list[FollowUpIn] = Field(default_factory=list[FollowUpIn], max_length=MAX_QUESTIONS)

    def as_answers(self, today: date) -> RoadmapAnswers:
        """The answers, by the rules the pages apply too."""
        try:
            return RoadmapAnswers.model_validate(
                self.model_dump(include=set(RoadmapAnswers.model_fields)), context={"today": today}
            )
        except ValidationError as exc:
            fields = [str(error["loc"][0]) for error in exc.errors()]
            errors = [FieldError(location=f"body.{f}", message=ANSWER_ERRORS[f]) for f in fields]
            detail = " ".join(error.message for error in errors)
            raise ProblemError(INVALID_REQUEST, detail, errors=errors) from exc

    def as_follow_ups(self) -> tuple[FollowUpAnswer, ...]:
        """The answered questions, tidied as the pages do."""
        return answered(
            [given.question for given in self.follow_ups],
            [given.answer for given in self.follow_ups],
        )


class NewRoadmap(LearningAnswers):
    """A goal template to work towards, and how the developer wants to learn."""

    model_config = ConfigDict(
        json_schema_extra={
            "examples": [
                {
                    "template_id": "python-backend",
                    "hours_per_week": 10,
                    "target_date": "2030-06-01",
                    "preferred_format": "hands-on",
                    "target_domain": "fintech",
                    "follow_ups": [{"question": "Which kind of service?", "answer": "Payments"}],
                }
            ]
        }
    )

    template_id: str = Field(description="From `GET /api/v1/goal-templates`.")


class FollowUpAnswerOut(BaseModel):
    """An answered follow-up question; the AI reads them with the goal."""

    question: str
    answer: str


class RoadmapOut(BaseModel):
    """One goal of the developer, with how far its path is."""

    id: int
    goal: str = Field(description="The goal in words.", examples=["Python backend"])
    goal_type: GoalType
    goal_source: GoalSource = Field(
        description="Where the target skills came from: a template, the AI, or (`fallback`)"
        " the closest template because the AI failed."
    )
    template_id: str | None
    is_active: bool = Field(description="At most one roadmap is active.")
    hours_per_week: int
    target_date: date | None
    preferred_format: LearningFormat
    target_domain: str | None
    purpose: Purpose | None = Field(
        description="Of a new stack: to get a job, or to build something."
    )
    priority_source: PrioritySource = Field(
        description="What orders the path: see its `market` or its `product-needs`."
    )
    follow_ups: list[FollowUpAnswerOut]
    progress: ProgressOut
    updated_at: UtcDatetime | None = Field(
        description="When its latest path version was made; none before the path is first read."
    )

    @classmethod
    def of(cls, row: RoadmapRow) -> Self:
        roadmap = row.roadmap
        assert roadmap.id is not None  # a stored roadmap
        return cls(
            id=roadmap.id,
            goal=roadmap.goal_text,
            goal_type=roadmap.goal_type,
            goal_source=roadmap.goal_source,
            template_id=roadmap.template_id,
            is_active=roadmap.is_active,
            hours_per_week=roadmap.hours_per_week,
            target_date=roadmap.target_date,
            preferred_format=roadmap.preferred_format,
            target_domain=roadmap.target_domain,
            purpose=roadmap.purpose,
            priority_source=roadmap.priority_source,
            follow_ups=[
                FollowUpAnswerOut(question=given.question, answer=given.answer)
                for given in roadmap.follow_ups
            ],
            progress=ProgressOut.of(row.progress),
            updated_at=row.updated,
        )


@router.get("/goal-templates", operation_id="list_goal_templates")
def list_goal_templates(
    roadmaps: ApiRoadmaps, goal_templates: GoalTemplates
) -> list[GoalTemplateOut]:
    """The ready-made goals a roadmap can be made from."""
    skills = [
        target.skill_id for template in goal_templates.values() for target in template.targets
    ]
    label = roadmaps.labeller(skills)
    return [GoalTemplateOut.of(template, label) for template in goal_templates.values()]


@router.get("/known-domains", operation_id="list_known_domains")
def list_known_domains() -> list[str]:
    """The domains to suggest where one is asked for; any other may be given too."""
    return list(DOMAINS)


@router.get("/roadmaps", operation_id="list_roadmaps")
def list_roadmaps(roadmaps: ApiRoadmaps) -> list[RoadmapOut]:
    """The developer's roadmaps, the latest updated first. Like reading the header, this first
    re-plans the active one when the profile or the gap changed; the others show as they were
    last planned."""
    return [RoadmapOut.of(row) for row in roadmap_rows(roadmaps)]


@router.post(
    "/roadmaps",
    operation_id="create_roadmap",
    status_code=status.HTTP_201_CREATED,
    responses={
        status.HTTP_200_OK: {
            "model": RoadmapOut,
            "description": "The template had a roadmap: it is active again, with its own answers",
        },
        **problem_responses(*WRITE_PROBLEMS, ROADMAPS_CHANGED),
    },
)
def create_roadmap(
    roadmaps: ApiRoadmaps,
    goal_templates: GoalTemplates,
    today: Today,
    new: NewRoadmap,
    response: Response,
) -> RoadmapOut:
    """Make a roadmap from a goal template, or reopen the one made from it before; either
    way it becomes the active one."""
    template = goal_templates.get(new.template_id)
    if template is None:
        raise invalid("body.template_id", "No such goal template.")
    answers = new.as_answers(today)
    roadmap = _earlier(roadmaps, template)
    if roadmap is not None:
        roadmaps.activate(roadmap)
        response.status_code = status.HTTP_200_OK
    else:
        roadmap = new_template_roadmap(roadmaps.developer, template, answers, new.as_follow_ups())
        try:
            roadmaps.activate(roadmap)
        except IntegrityError as exc:  # a concurrent request made this template's roadmap first
            roadmaps.session.rollback()
            roadmap = _earlier(roadmaps, template)
            if roadmap is None:
                raise ProblemError(ROADMAPS_CHANGED, "Try again.") from exc
            roadmaps.activate(roadmap)
            response.status_code = status.HTTP_200_OK
    response.headers["Location"] = f"{API_PREFIX}/roadmaps/{roadmap.id}"
    return RoadmapOut.of(roadmap_row(roadmaps, roadmap))


def _earlier(roadmaps: Roadmaps, template: GoalTemplate) -> Roadmap | None:
    return template_roadmap(roadmaps.session, roadmaps.developer, template.id)


@router.get(
    "/roadmaps/{roadmap_id}",  # noqa: FAST003 (`OwnRoadmap` reads it)
    operation_id="get_roadmap",
    responses=problem_responses(NOT_FOUND),
)
def get_roadmap(roadmaps: ApiRoadmaps, roadmap: OwnRoadmap) -> RoadmapOut:
    """One roadmap, as it was last planned."""
    return RoadmapOut.of(roadmap_row(roadmaps, roadmap))
