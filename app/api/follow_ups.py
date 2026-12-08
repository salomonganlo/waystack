"""Follow-up questions: after a goal is entered, ask up to three AI-generated questions
about it, next to the fixed ones, before the roadmap is made.

The goal is a goal template (`template_id`) or a free-text goal (`goal_text` and
`goal_type`). When the AI fails, only the fixed questions are asked, with the AI
unavailable notice; the roadmap can be made either way.
"""

from datetime import date
from typing import Annotated, Any

from fastapi import APIRouter, Form, HTTPException, Request, status
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import HTMLResponse, Response

from app.agent.follow_ups import ask_follow_ups
from app.api.free_text_goals import goal_error
from app.api.profile import profile_rows
from app.api.roadmaps import (
    DEFAULT_ANSWERS,
    open_roadmap,
    render_goal_panel,
    template_roadmap,
    validated_answers,
)
from app.domain.goal_templates import GoalTemplate
from app.domain.profile import GoalType, LearningFormat, RatedSkill
from app.htmx import is_htmx
from app.roadmaps import Roadmaps
from app.site_header import site_header
from app.web import CurrentRoadmaps, GoalTemplates, Planner, Today, release_connection, templates

router = APIRouter(prefix="/roadmaps")


@router.post("/questions", response_class=HTMLResponse)
async def ask_questions(
    request: Request,
    roadmaps: CurrentRoadmaps,
    goal_templates: GoalTemplates,
    planner: Planner,
    today: Today,
    template_id: Annotated[str, Form()] = "",
    goal_text: Annotated[str, Form()] = "",
    goal_type: Annotated[str, Form()] = GoalType.ROLE.value,
    hours_per_week: Annotated[str, Form()] = DEFAULT_ANSWERS["hours_per_week"],
    target_date: Annotated[str, Form()] = DEFAULT_ANSWERS["target_date"],
    preferred_format: Annotated[str, Form()] = DEFAULT_ANSWERS["preferred_format"],
    target_domain: Annotated[str, Form()] = DEFAULT_ANSWERS["target_domain"],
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
        "target_domain": target_domain,
    }
    goal = await run_in_threadpool(
        _goal_to_ask_about, request, roadmaps, goal_templates, today, template_id, form
    )
    if isinstance(goal, Response):
        return goal
    text, kind, profile = goal
    result = await ask_follow_ups(text, kind, planner, profile)
    context = {
        "template_id": template_id,
        "goal_text": text,
        "goal_type": kind,
        "answers": form,
        "formats": list(LearningFormat),
        "questions": result.value,
        "ai_unavailable": not result.ai_available,
        "ai_unavailable_reason": result.reason,
    }
    return await run_in_threadpool(_follow_up_page, request, roadmaps, today, context)


def _follow_up_page(
    request: Request, roadmaps: Roadmaps, today: date, context: dict[str, Any]
) -> Response:
    """The follow-up form alone for HTMX, with the AI unavailable notice swapped out of
    band; a plain form post (no JS) gets the whole page, with the notice in its own slot."""
    if is_htmx(request):
        return templates.TemplateResponse(
            request, "partials/follow_up_form.html", {**context, "ai_notice_oob": True}
        )
    return templates.TemplateResponse(
        request,
        "follow_up.html",
        {
            **context,
            "ai_notice_oob": False,
            "developer": roadmaps.developer,
            **site_header(roadmaps, today),
        },
    )


def _goal_to_ask_about(
    request: Request,
    roadmaps: Roadmaps,
    goal_templates: dict[str, GoalTemplate],
    today: date,
    template_id: str,
    form: dict[str, str],
) -> tuple[str, GoalType, list[RatedSkill]] | Response:
    """The goal's text and type with the developer's skill profile, or the page that
    answers without questions: the earlier roadmap of a goal template, or the goal panel
    with the error."""
    if template_id:
        template = goal_templates.get(template_id)
        if template is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "No such goal template.")
        if earlier := template_roadmap(roadmaps.session, roadmaps.developer, template_id):
            return open_roadmap(request, roadmaps, earlier)
        text, kind = template.name, template.goal_type
    else:
        text = " ".join(form["goal_text"].split())
        if error := goal_error(text, form["goal_type"]):
            return render_goal_panel(
                request,
                roadmaps,
                today,
                answers=form,
                error=error,
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            )
        kind = GoalType(form["goal_type"])  # checked by goal_error
    answers = validated_answers(request, roadmaps, form, today)
    if isinstance(answers, HTMLResponse):
        return answers
    profile = [
        RatedSkill(row.label, row.level, row.years)
        for row in profile_rows(roadmaps.session, roadmaps.graph, roadmaps.developer)
    ]
    release_connection(roadmaps.session)
    return text, kind, profile
