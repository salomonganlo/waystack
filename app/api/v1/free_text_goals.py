"""JSON API: the follow-up questions about a goal, and roadmaps made from a goal in the
developer's own words.

The database work runs in the threadpool before and after the AI call, and holds no
connection while it is awaited (D15).
"""

from dataclasses import dataclass
from typing import Self

from fastapi import APIRouter, Response, status
from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel, ConfigDict, Field, model_validator
from sqlalchemy.exc import IntegrityError

from app.agent.follow_ups import ask_follow_ups
from app.agent.graph import GoalPlan, plan_goal
from app.api.v1.ai import AiAnswer, ApiPlanner, ai_unavailable, model_switch
from app.api.v1.dependencies import ApiRoadmaps
from app.api.v1.goals import LearningAnswers, RoadmapOut
from app.api.v1.problems import (
    API_PREFIX,
    GOAL_TEMPLATE_NEEDED,
    INVALID_REQUEST,
    ROADMAPS_CHANGED,
    WRITE_PROBLEMS,
    ProblemError,
    invalid,
    problem_responses,
)
from app.api.v1.schemas import RequestModel
from app.domain.follow_ups import FollowUp, QuestionKind
from app.domain.goal_templates import GoalTemplate
from app.domain.product_needs import Purpose
from app.domain.profile import MAX_GOAL_TEXT, GoalType, RatedSkill
from app.goals import (
    PICK_A_TEMPLATE,
    FreeTextGoal,
    goal_error,
    new_free_text_roadmap,
    roadmap_row,
    template_roadmap,
)
from app.llm.failures import AIResult
from app.roadmaps import Roadmaps
from app.skill_profile import rated_profile
from app.web import GoalTemplates, Today, release_connection

router = APIRouter(tags=["Goals and roadmaps"])

GOAL_DESCRIPTION = f"The goal in the developer's own words, in 1 to {MAX_GOAL_TEXT} characters."


def _goal_text(goal: str, kind: GoalType) -> str:
    """The goal with its whitespace collapsed; one that the pages refuse is refused."""
    text = " ".join(goal.split())
    if error := goal_error(text, kind):
        raise invalid("body.goal", error)
    return text


class GoalToAskAbout(RequestModel):
    """A free-text goal, or a goal template: exactly one of `goal` and `template_id`."""

    model_config = ConfigDict(
        json_schema_extra={
            "examples": [
                {"goal": "Build a booking app for a clinic", "goal_type": "project"},
                {"template_id": "python-backend"},
            ]
        }
    )

    goal: str | None = Field(default=None, description=GOAL_DESCRIPTION)
    goal_type: GoalType = Field(
        default=GoalType.ROLE, description="Of a free-text goal; a template has its own."
    )
    template_id: str | None = Field(default=None, description="From `GET /api/v1/goal-templates`.")

    @model_validator(mode="after")
    def one_goal(self) -> Self:
        if (self.goal is None) == (self.template_id is None):
            raise ValueError("send either a goal or a template_id")
        return self


class FollowUpOut(BaseModel):
    """A generated question that makes the goal precise. It may be skipped."""

    text: str
    kind: QuestionKind
    options: list[str] = Field(description="Of a single choice; empty for a short text.")

    @classmethod
    def of(cls, question: FollowUp) -> Self:
        return cls(text=question.text, kind=question.kind, options=list(question.options))


class GoalQuestionsOut(AiAnswer):
    """What to ask before the roadmap is made, besides the fixed questions."""

    questions: list[FollowUpOut] = Field(
        description="At most three; none when the goal is precise enough or the AI failed."
    )
    asks_purpose: bool = Field(
        description="Ask whether this new stack is for a job or to build something: `purpose`."
    )
    existing_roadmap_id: int | None = Field(
        description="Set when this template has a roadmap, with its own answers, that"
        " `POST /api/v1/roadmaps` opens again: nothing is asked."
    )


@dataclass(frozen=True, slots=True)
class _Question:
    """What the AI is asked about a goal."""

    text: str
    kind: GoalType
    profile: tuple[RatedSkill, ...]


def _question(
    roadmaps: Roadmaps, goal_templates: dict[str, GoalTemplate], goal: GoalToAskAbout
) -> _Question | GoalQuestionsOut:
    """The goal with the developer's skill profile; or the answer without questions, for a
    goal template that has a roadmap already."""
    if goal.template_id is not None:
        template = goal_templates.get(goal.template_id)
        if template is None:
            raise invalid("body.template_id", "No such goal template.")
        earlier = template_roadmap(roadmaps.session, roadmaps.developer, template.id)
        if earlier is not None:
            return GoalQuestionsOut(
                questions=[],
                asks_purpose=False,
                existing_roadmap_id=earlier.id,
                ai_unavailable=None,
                model_switch=None,
            )
        text, kind = template.name, template.goal_type
    else:
        text, kind = _goal_text(goal.goal or "", goal.goal_type), goal.goal_type
    question = _Question(text, kind, rated_profile(roadmaps))
    release_connection(roadmaps.session)
    return question


@router.post(
    "/goal-questions",
    operation_id="ask_goal_questions",
    responses=problem_responses(*WRITE_PROBLEMS),
)
async def ask_goal_questions(
    roadmaps: ApiRoadmaps, goal_templates: GoalTemplates, planner: ApiPlanner, goal: GoalToAskAbout
) -> GoalQuestionsOut:
    """Ask the AI for the follow-up questions of a goal; nothing is stored. When the AI
    fails there are none, `ai_unavailable` says why, and the roadmap can be made without."""
    question = await run_in_threadpool(_question, roadmaps, goal_templates, goal)
    if isinstance(question, GoalQuestionsOut):
        return question
    result = await ask_follow_ups(question.text, question.kind, planner, question.profile)
    return GoalQuestionsOut(
        questions=[FollowUpOut.of(asked) for asked in result.value],
        asks_purpose=goal.template_id is None and question.kind is GoalType.NEW_STACK,
        existing_roadmap_id=None,
        ai_unavailable=ai_unavailable(result),
        model_switch=model_switch(),
    )


class NewFreeTextRoadmap(LearningAnswers):
    """A goal in the developer's own words, and how they want to learn."""

    model_config = ConfigDict(
        json_schema_extra={
            "examples": [
                {
                    "goal": "Build a booking app for a clinic",
                    "goal_type": "project",
                    "follow_ups": [{"question": "Who books?", "answer": "The patients"}],
                    "hours_per_week": 10,
                    "target_date": "2030-06-01",
                    "preferred_format": "hands-on",
                    "target_domain": "healthtech",
                }
            ]
        }
    )

    goal: str = Field(description=GOAL_DESCRIPTION)
    goal_type: GoalType = GoalType.ROLE
    purpose: Purpose | None = Field(
        default=None, description="Of a new stack only; ignored for any other goal type."
    )


class FreeTextRoadmapOut(RoadmapOut, AiAnswer):
    """The roadmap made for a free-text goal. When the AI failed, its target skills are those
    of the closest goal template (`goal_source` is `fallback`)."""


def _free_text_goal(roadmaps: Roadmaps, new: NewFreeTextRoadmap, today: Today) -> FreeTextGoal:
    text = _goal_text(new.goal, new.goal_type)
    answers = new.as_answers(today)
    release_connection(roadmaps.session)
    return FreeTextGoal(text, new.goal_type, answers, new.as_follow_ups())


def _open(
    roadmaps: Roadmaps, goal: FreeTextGoal, result: AIResult[GoalPlan | None]
) -> FreeTextRoadmapOut:
    roadmap = new_free_text_roadmap(roadmaps, goal, result)
    if roadmap is None:
        reason = f" AI is unavailable: {result.reason}." if result.reason else ""
        raise ProblemError(GOAL_TEMPLATE_NEEDED, PICK_A_TEMPLATE + reason)
    try:
        roadmaps.activate(roadmap)
    except IntegrityError as exc:  # a concurrent request made another roadmap the active one
        roadmaps.session.rollback()
        raise ProblemError(ROADMAPS_CHANGED, "Try again.") from exc
    return FreeTextRoadmapOut(
        **dict(RoadmapOut.of(roadmap_row(roadmaps, roadmap))),
        ai_unavailable=ai_unavailable(result),
        model_switch=model_switch(),
    )


@router.post(
    "/roadmaps/free-text",
    operation_id="create_free_text_roadmap",
    status_code=status.HTTP_201_CREATED,
    responses=problem_responses(
        *WRITE_PROBLEMS, INVALID_REQUEST, GOAL_TEMPLATE_NEEDED, ROADMAPS_CHANGED
    ),
)
async def create_free_text_roadmap(
    roadmaps: ApiRoadmaps,
    planner: ApiPlanner,
    today: Today,
    new: NewFreeTextRoadmap,
    response: Response,
) -> FreeTextRoadmapOut:
    """Make a roadmap from a goal in the developer's own words, interpreted by the AI; it
    becomes the active one. When the AI fails, the closest goal template is used and
    `ai_unavailable` says why; with none close enough, nothing is made and the problem
    `goal-template-needed` asks for a goal template (`POST /api/v1/roadmaps`)."""
    goal = await run_in_threadpool(_free_text_goal, roadmaps, new, today)
    result = await plan_goal(goal.text, goal.kind, planner, goal.follow_ups)
    roadmap = await run_in_threadpool(_open, roadmaps, goal, result)
    response.headers["Location"] = f"{API_PREFIX}/roadmaps/{roadmap.id}"
    return roadmap
