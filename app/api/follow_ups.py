"""Follow-up questions: after a goal is entered, ask up to three AI-generated questions
about it, next to the fixed ones, before the roadmap is made.

The goal is a goal template (`template_id`) or a free-text goal (`goal_text` and
`goal_type`). When the AI fails, only the fixed questions are asked, with the AI
unavailable notice; the roadmap can be made either way.
"""

from typing import Annotated

from fastapi import APIRouter, Form, HTTPException, Request, status
from fastapi.responses import HTMLResponse, Response

from app.agent.follow_ups import ask_follow_ups
from app.api.free_text_goals import goal_error
from app.api.roadmaps import (
    DEFAULT_ANSWERS,
    open_roadmap,
    render_goal_panel,
    template_roadmap,
    validated_answers,
)
from app.domain.profile import GoalType, LearningFormat
from app.web import CurrentDeveloper, DbSession, GoalTemplates, Planner, Today, templates

router = APIRouter(prefix="/roadmaps")


@router.post("/questions", response_class=HTMLResponse)
async def ask_questions(
    request: Request,
    session: DbSession,
    goal_templates: GoalTemplates,
    planner: Planner,
    developer: CurrentDeveloper,
    today: Today,
    template_id: Annotated[str, Form()] = "",
    goal_text: Annotated[str, Form()] = "",
    goal_type: Annotated[str, Form()] = GoalType.ROLE.value,
    hours_per_week: Annotated[str, Form()] = DEFAULT_ANSWERS["hours_per_week"],
    target_date: Annotated[str, Form()] = DEFAULT_ANSWERS["target_date"],
    preferred_format: Annotated[str, Form()] = DEFAULT_ANSWERS["preferred_format"],
) -> Response:
    """The follow-up form for a goal: generated questions (if the AI answered), the fixed
    ones with the answers given so far, and the button that makes the roadmap. A goal
    template with an earlier roadmap reopens that roadmap at once, with no questions."""
    form = {
        "goal_text": goal_text,
        "goal_type": goal_type,
        "hours_per_week": hours_per_week,
        "target_date": target_date,
        "preferred_format": preferred_format,
    }
    if template_id:
        template = goal_templates.get(template_id)
        if template is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "No such goal template.")
        if earlier := template_roadmap(session, developer, template_id):
            return open_roadmap(request, session, earlier)
        text, kind = template.name, template.goal_type
    else:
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
        kind = GoalType(goal_type)  # checked by goal_error
    answers = validated_answers(request, session, developer, form, today)
    if isinstance(answers, HTMLResponse):
        return answers

    result = await ask_follow_ups(text, kind, planner)
    return templates.TemplateResponse(
        request,
        "partials/follow_up_form.html",
        {
            "template_id": template_id,
            "goal_text": text,
            "goal_type": kind,
            "answers": form,
            "formats": list(LearningFormat),
            "questions": result.value,
            "ai_unavailable": not result.ai_available,
            "ai_unavailable_reason": result.reason,
            "ai_notice_oob": True,
        },
    )
