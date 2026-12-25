"""Free-text goals: the planner graph turns the developer's own words into target skills.

The AI interprets the goal when it can; otherwise the closest goal template is used and
the roadmap carries the AI unavailable notice. With no template close enough, the
developer is asked to pick one.
"""

from datetime import date
from typing import Annotated, Any

from fastapi import APIRouter, Form, Request, status
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import HTMLResponse, Response
from sqlalchemy.exc import IntegrityError

from app.agent.graph import GoalPlan, plan_goal
from app.api.roadmaps import (
    DEFAULT_ANSWERS,
    open_roadmap,
    posted_follow_ups,
    render_goal_panel,
    render_roadmaps_changed,
    validated_answers,
)
from app.domain.follow_ups import answered
from app.domain.profile import GoalType
from app.goals import (
    PICK_A_TEMPLATE,
    FreeTextGoal,
    RoadmapAnswers,
    goal_error,
    new_free_text_roadmap,
)
from app.llm.failures import AIResult
from app.roadmaps import Roadmaps
from app.web import CurrentRoadmaps, Planner, Today, flash_model_switch, release_connection

router = APIRouter(prefix="/roadmaps")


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
    goal = FreeTextGoal(text, GoalType(goal_type), answers, follow_ups)  # checked above
    result = await plan_goal(goal.text, goal.kind, planner, goal.follow_ups)
    return await run_in_threadpool(
        _open_planned_roadmap, request, roadmaps, today, form, goal, result
    )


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
    goal: FreeTextGoal,
    result: AIResult[GoalPlan | None],
) -> Response:
    """Open the roadmap for the planned goal; without a plan, ask to pick a template."""
    roadmap = new_free_text_roadmap(roadmaps, goal, result)
    if roadmap is None:
        return render_goal_panel(
            request,
            roadmaps,
            today,
            answers=form,
            notice=PICK_A_TEMPLATE,
            ai_unavailable_reason=result.reason,
        )
    try:
        opened = open_roadmap(request, roadmaps, roadmap)
    except IntegrityError:  # a concurrent request made another roadmap the active one
        roadmaps.session.rollback()
        return render_roadmaps_changed(request, roadmaps, today, form)
    flash_model_switch(request)
    return opened
