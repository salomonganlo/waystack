"""Free-text goals: the planner graph turns the developer's own words into target skills.

The AI interprets the goal when it can; otherwise the closest goal template is used and
the roadmap carries the AI unavailable notice. With no template close enough, the
developer is asked to pick one.
"""

from dataclasses import dataclass
from datetime import date
from typing import Annotated, Any

from fastapi import APIRouter, Form, Request, status
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import HTMLResponse, Response
from sqlmodel import Session

from app.agent.graph import GoalPlan, plan_goal
from app.api.roadmaps import (
    DEFAULT_ANSWERS,
    RoadmapAnswers,
    open_roadmap,
    posted_follow_ups,
    render_goal_panel,
    validated_answers,
)
from app.domain.follow_ups import FollowUpAnswer, answered
from app.domain.profile import MAX_GOAL_TEXT, GoalSource, GoalType
from app.domain.skill_graph import SkillGraph, skill_name_key
from app.llm.failures import AIResult
from app.models import Roadmap, RoadmapFollowUp, RoadmapTarget
from app.roadmaps import Roadmaps
from app.skill_profile import custom_skill_named
from app.web import CurrentRoadmaps, Planner, Today, flash_model_switch, release_connection

router = APIRouter(prefix="/roadmaps")

GOAL_TEXT_ERROR = f"Describe your goal in 1 to {MAX_GOAL_TEXT} characters."
GOAL_TYPE_ERROR = "Choose a goal type: role, project or new stack."
PICK_A_TEMPLATE = "We could not turn your goal into skills: pick one of the goal templates."


@router.post("/free-text")
async def choose_free_text_goal(
    request: Request,
    roadmaps: CurrentRoadmaps,
    planner: Planner,
    today: Today,
    goal_text: Annotated[str, Form()] = "",
    goal_type: Annotated[str, Form()] = GoalType.ROLE.value,
    hours_per_week: Annotated[str, Form()] = DEFAULT_ANSWERS["hours_per_week"],
    target_date: Annotated[str, Form()] = DEFAULT_ANSWERS["target_date"],
    preferred_format: Annotated[str, Form()] = DEFAULT_ANSWERS["preferred_format"],
    target_domain: Annotated[str, Form()] = DEFAULT_ANSWERS["target_domain"],
    purpose: Annotated[str, Form()] = "",
    follow_up_question: Annotated[list[str] | None, Form()] = None,
    follow_up_answer: Annotated[list[str] | None, Form()] = None,
) -> Response:
    """Open a roadmap for a free-text goal, interpreted by AI or matched to a template."""
    form = {
        "goal_text": goal_text,
        "goal_type": goal_type,
        "hours_per_week": hours_per_week,
        "target_date": target_date,
        "preferred_format": preferred_format,
        "target_domain": target_domain,
        "purpose": purpose,
    }
    text = " ".join(goal_text.split())
    goal = {
        "template_id": "",
        "goal_text": text,
        "goal_type": goal_type,
        **posted_follow_ups(follow_up_question, follow_up_answer),
    }
    answers = await run_in_threadpool(_checked_answers, request, roadmaps, today, form, goal)
    if isinstance(answers, HTMLResponse):
        return answers
    follow_ups = answered(follow_up_question or [], follow_up_answer or [])
    kind = GoalType(goal_type)  # checked above
    if kind is not GoalType.NEW_STACK:  # only a new stack asks "for a job, or to build?"
        answers = answers.model_copy(update={"purpose": None})
    goal = _FreeTextGoal(text, kind, answers, follow_ups)
    result = await plan_goal(goal.text, goal.kind, planner, goal.follow_ups)
    return await run_in_threadpool(
        _open_planned_roadmap, request, roadmaps, today, form, goal, result
    )


@dataclass(frozen=True, slots=True)
class _FreeTextGoal:
    """A valid free-text goal with its answers, ready for the planner."""

    text: str
    kind: GoalType
    answers: RoadmapAnswers
    follow_ups: tuple[FollowUpAnswer, ...]


def _checked_answers(
    request: Request,
    roadmaps: Roadmaps,
    today: date,
    form: dict[str, str],
    goal: dict[str, Any],
) -> RoadmapAnswers | HTMLResponse:
    """The valid roadmap answers; else the goal panel with the goal's error, or the
    questions page with the answers' error."""
    if error := goal_error(goal["goal_text"], goal["goal_type"]):
        return render_goal_panel(
            request,
            roadmaps,
            today,
            answers=form,
            error=error,
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
        )
    answers = validated_answers(request, roadmaps, today, form, goal)
    release_connection(roadmaps.session)
    return answers


def _open_planned_roadmap(
    request: Request,
    roadmaps: Roadmaps,
    today: date,
    form: dict[str, str],
    goal: _FreeTextGoal,
    result: AIResult[GoalPlan | None],
) -> Response:
    """Open the roadmap for the planned goal; without a plan, ask to pick a template."""
    if result.value is None:
        return render_goal_panel(
            request,
            roadmaps,
            today,
            answers=form,
            notice=PICK_A_TEMPLATE,
            ai_unavailable_reason=result.reason,
        )
    session, developer = roadmaps.session, roadmaps.developer
    assert developer.id is not None  # a stored developer
    roadmap = Roadmap(
        developer_id=developer.id,
        goal_type=goal.kind,
        goal_text=goal.text,
        template_id=result.value.template.id if result.value.template else None,
        goal_source=GoalSource.AI if result.ai_available else GoalSource.FALLBACK,
        ai_unavailable_reason=result.reason,
        **goal.answers.model_dump(),
        targets=_roadmap_targets(session, roadmaps.graph, result.value),
        follow_ups=RoadmapFollowUp.storing(goal.follow_ups),
    )
    flash_model_switch(request)
    return open_roadmap(request, roadmaps, roadmap)


def goal_error(text: str, goal_type: str) -> str | None:
    if not text or len(text) > MAX_GOAL_TEXT or "\x00" in text:  # Postgres stores no NUL
        return GOAL_TEXT_ERROR
    if goal_type not in GoalType:
        return GOAL_TYPE_ERROR
    return None


def _roadmap_targets(session: Session, graph: SkillGraph, plan: GoalPlan) -> list[RoadmapTarget]:
    """A graph skill target as is; a custom skill by its stored row, created if new. New rows
    are made in one order, by name: on Postgres, two goals naming the same new skills in
    opposite orders would each wait for the other."""
    names = {target.skill for target in plan.targets if isinstance(target.skill, str)}
    custom_ids = {
        name: custom_skill_named(session, graph, name).id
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
