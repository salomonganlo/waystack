"""Free-text goals: the planner graph turns the developer's own words into target skills.

The AI interprets the goal when it can; otherwise the closest goal template is used and
the roadmap carries the AI unavailable notice. With no template close enough, the
developer is asked to pick one.
"""

from typing import Annotated

from fastapi import APIRouter, Form, Request, status
from fastapi.responses import HTMLResponse, Response
from sqlmodel import Session

from app.agent.graph import GoalPlan, plan_goal
from app.api.profile import custom_skill_named
from app.api.roadmaps import (
    DEFAULT_ANSWERS,
    ensure_no_active_roadmap,
    open_roadmap,
    render_goal_panel,
    validated_answers,
)
from app.domain.follow_ups import answered
from app.domain.goal_interpretation import GoalTarget
from app.domain.profile import GoalSource, GoalType
from app.domain.skill_graph import SkillGraph
from app.models import Roadmap, RoadmapFollowUp, RoadmapTarget
from app.web import CurrentDeveloper, DbSession, Graph, Planner, Today

router = APIRouter(prefix="/roadmaps")

MAX_GOAL_TEXT = 300
GOAL_TEXT_ERROR = f"Describe your goal in 1 to {MAX_GOAL_TEXT} characters."
GOAL_TYPE_ERROR = "Choose a goal type: role, project or new stack."
PICK_A_TEMPLATE = "We could not turn your goal into skills: pick one of the goal templates."


@router.post("/free-text")
async def choose_free_text_goal(
    request: Request,
    session: DbSession,
    graph: Graph,
    planner: Planner,
    developer: CurrentDeveloper,
    today: Today,
    goal_text: Annotated[str, Form()] = "",
    goal_type: Annotated[str, Form()] = GoalType.ROLE.value,
    hours_per_week: Annotated[str, Form()] = DEFAULT_ANSWERS["hours_per_week"],
    target_date: Annotated[str, Form()] = DEFAULT_ANSWERS["target_date"],
    preferred_format: Annotated[str, Form()] = DEFAULT_ANSWERS["preferred_format"],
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
    }
    text = " ".join(goal_text.split())
    if error := goal_error(text, goal_type):
        return render_goal_panel(
            request,
            session,
            developer,
            answers=form,
            error=error,
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
        )
    answers = validated_answers(request, session, developer, form, today)
    if isinstance(answers, HTMLResponse):
        return answers
    ensure_no_active_roadmap(session, developer)  # before spending an AI call

    kind = GoalType(goal_type)  # checked by goal_error
    follow_ups = answered(follow_up_question or [], follow_up_answer or [])
    result = await plan_goal(text, kind, planner, follow_ups)
    if result.value is None:
        return render_goal_panel(
            request,
            session,
            developer,
            answers=form,
            notice=PICK_A_TEMPLATE,
            ai_unavailable_reason=result.reason,
        )
    assert developer.id is not None  # a stored developer
    roadmap = Roadmap(
        developer_id=developer.id,
        goal_type=kind,
        goal_text=text,
        template_id=result.value.template.id if result.value.template else None,
        goal_source=GoalSource.AI if result.ai_available else GoalSource.FALLBACK,
        ai_unavailable_reason=result.reason,
        **answers.model_dump(),
        targets=_roadmap_targets(session, graph, result.value),
        follow_ups=RoadmapFollowUp.storing(follow_ups),
    )
    return open_roadmap(request, session, roadmap)


def goal_error(text: str, goal_type: str) -> str | None:
    if not text or len(text) > MAX_GOAL_TEXT:
        return GOAL_TEXT_ERROR
    if goal_type not in GoalType:
        return GOAL_TYPE_ERROR
    return None


def _roadmap_targets(session: Session, graph: SkillGraph, plan: GoalPlan) -> list[RoadmapTarget]:
    return [_roadmap_target(session, graph, target) for target in plan.targets]


def _roadmap_target(session: Session, graph: SkillGraph, target: GoalTarget) -> RoadmapTarget:
    """A graph skill target as is; a custom skill by its stored row, created if new."""
    if isinstance(target.skill, int):
        return RoadmapTarget(skill_id=target.skill, level=target.level, priority=target.priority)
    custom_skill = custom_skill_named(session, graph, target.skill)
    return RoadmapTarget(
        custom_skill_id=custom_skill.id, level=target.level, priority=target.priority
    )
