"""Goals and roadmaps: choose a goal template, then see the roadmap's gap."""

from dataclasses import asdict, dataclass
from datetime import date, datetime
from typing import Annotated, Any, cast

from fastapi import APIRouter, Form, HTTPException, Request, status
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from pydantic import (
    BaseModel,
    BeforeValidator,
    Field,
    ValidationError,
    ValidationInfo,
    field_validator,
)
from sqlalchemy.exc import IntegrityError
from sqlmodel import Session, col, select

from app.domain.domains import DOMAIN_ERROR, domain_key, optional_domain
from app.domain.follow_ups import MAX_QUESTIONS, FollowUp, QuestionKind, answered
from app.domain.market import MAX_MINIMUM_SAMPLE, MIN_MINIMUM_SAMPLE, MINIMUM_ERROR, NewSkill
from app.domain.path import MAX_HOURS_PER_WEEK
from app.domain.product_needs import Purpose
from app.domain.profile import GoalSource, GoalType, LearningFormat
from app.domain.progress import Progress
from app.domain.runway import MAX_BUFFER_WEEKS
from app.htmx import is_htmx
from app.models import (
    DEFAULT_HOURS_PER_WEEK,
    Developer,
    PathVersion,
    ProfileSkill,
    Roadmap,
    RoadmapFollowUp,
    RoadmapTarget,
)
from app.roadmap_page import (
    EvidenceFeedback,
    StepRow,
    change_rows,
    roadmap_page_context,
)
from app.roadmaps import Roadmaps
from app.site_header import NavItem, site_header
from app.web import (
    CurrentRoadmaps,
    GoalTemplates,
    RowId,
    Today,
    get_goal_templates,
    get_market_search,
    templates,
)

router = APIRouter(prefix="/roadmaps")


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

ROADMAPS_CHANGED = "Your roadmaps changed meanwhile. Choose your goal again."

DEFAULT_ANSWERS = {
    "hours_per_week": str(DEFAULT_HOURS_PER_WEEK),
    "target_date": "",
    "preferred_format": LearningFormat.HANDS_ON.value,
    "target_domain": "",
}


def goal_panel(
    request: Request,
    roadmaps: Roadmaps,
    *,
    answers: dict[str, str] | None = None,
    error: str | None = None,
    notice: str | None = None,
) -> dict[str, Any]:
    """Context for the goal panel of the profile page: the active roadmap, or the templates
    and the free-text goal with the roadmap questions (the posted `answers`, and an `error`
    when refused or a `notice` when the goal needs a template). While the skill profile is
    empty, the goal is the second of the numbered `first_steps` (#191)."""
    return {
        "active_roadmap": roadmaps.active(),
        "first_steps": not has_skills(roadmaps),
        "roadmap_rows": roadmap_rows(roadmaps),
        "goal_templates": get_goal_templates(request),
        "answers": answers or DEFAULT_ANSWERS,
        "formats": list(LearningFormat),
        "goal_types": list(GoalType),
        "goal_error": error,
        "goal_notice": notice,
    }


def has_skills(roadmaps: Roadmaps) -> bool:
    """Whether the developer's skill profile holds at least one skill."""
    first = select(ProfileSkill.id).where(ProfileSkill.developer_id == roadmaps.developer.id)
    return roadmaps.session.exec(first.limit(1)).first() is not None


def validated_answers(
    request: Request, roadmaps: Roadmaps, today: date, form: dict[str, str], goal: dict[str, Any]
) -> RoadmapAnswers | HTMLResponse:
    """The valid roadmap answers of `form`, or the questions page of `goal` (its
    `template_id`, `goal_text`, `goal_type` and any `follow_ups`) with the error (422):
    the fixed questions are asked there only (#191)."""
    try:
        return RoadmapAnswers.model_validate(form, context={"today": today})
    except ValidationError as exc:
        error = " ".join(dict.fromkeys(ANSWER_ERRORS[str(e["loc"][0])] for e in exc.errors()))
        return render_questions(request, roadmaps, today, {**goal, "answers": form}, error=error)


def posted_follow_ups(questions: list[str] | None, answers: list[str] | None) -> dict[str, Any]:
    """The follow-up questions a refused form posted, as short-text questions filled with
    the answers given: their options are not posted back."""
    questions = (questions or [])[:MAX_QUESTIONS]
    return {
        "questions": tuple(FollowUp(text, QuestionKind.SHORT_TEXT) for text in questions),
        "given_answers": dict(zip(questions, answers or [], strict=False)),
    }


def render_questions(
    request: Request,
    roadmaps: Roadmaps,
    today: date,
    context: dict[str, Any],
    *,
    error: str | None = None,
) -> HTMLResponse:
    """The questions page of a goal: the follow-up form alone for HTMX, with the AI
    unavailable notice swapped out of band; a plain form post (no JS) gets the whole page,
    with the notice in its own slot. A refused answer shows `error` with 422."""
    context = {"formats": list(LearningFormat), "answers_error": error, **context}
    status_code = status.HTTP_422_UNPROCESSABLE_CONTENT if error else status.HTTP_200_OK
    if is_htmx(request):
        return templates.TemplateResponse(
            request,
            "partials/follow_up_form.html",
            {**context, "ai_notice_oob": True},
            status_code=status_code,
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
        status_code=status_code,
    )


def render_goal_panel(
    request: Request,
    roadmaps: Roadmaps,
    today: date,
    *,
    status_code: int = status.HTTP_200_OK,
    ai_unavailable_reason: str | None = None,
    **context: Any,
) -> HTMLResponse:
    """The goal panel alone for HTMX, with an `ai_unavailable_reason` the AI unavailable
    notice too, swapped out of band into the page's notice slot; a plain form post gets the
    whole new-goal page, which shows the notice in its own slot."""
    htmx = is_htmx(request)
    context = {
        **goal_panel(request, roadmaps, **context),
        "ai_unavailable": ai_unavailable_reason is not None,
        "ai_unavailable_reason": ai_unavailable_reason,
        "ai_notice_oob": htmx,
        "choosing": True,
    }
    if htmx:
        return templates.TemplateResponse(
            request, "partials/goal_panel.html", context, status_code=status_code
        )
    return templates.TemplateResponse(
        request,
        "new_goal.html",
        {
            **context,
            "developer": roadmaps.developer,
            **site_header(roadmaps, today),
        },
        status_code=status_code,
    )


def open_roadmap(request: Request, roadmaps: Roadmaps, roadmap: Roadmap) -> Response:
    """Make `roadmap` (new or stored) the developer's one active roadmap and go to it: a
    redirect, as HTMX or a browser wants. The others stay as they are, only inactive."""
    roadmaps.activate(roadmap)
    location = f"/roadmaps/{roadmap.id}"
    if is_htmx(request):
        return Response(headers={"HX-Redirect": location})
    return RedirectResponse(location, status_code=status.HTTP_303_SEE_OTHER)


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


@router.post("")
def choose_goal_template(
    request: Request,
    roadmaps: CurrentRoadmaps,
    goal_templates: GoalTemplates,
    today: Today,
    template_id: Annotated[str, Form()],
    hours_per_week: Annotated[str, Form()] = DEFAULT_ANSWERS["hours_per_week"],
    target_date: Annotated[str, Form()] = DEFAULT_ANSWERS["target_date"],
    preferred_format: Annotated[str, Form()] = DEFAULT_ANSWERS["preferred_format"],
    target_domain: Annotated[str, Form()] = DEFAULT_ANSWERS["target_domain"],
    follow_up_question: Annotated[list[str] | None, Form()] = None,
    follow_up_answer: Annotated[list[str] | None, Form()] = None,
) -> Response:
    """Open a roadmap for a goal template, with the answered follow-up questions, or reopen
    the earlier roadmap of that template; answer HTMX with a redirect, or the goal panel
    with an error (422) when an answer is refused or (409) when the roadmaps changed meanwhile."""
    session, developer = roadmaps.session, roadmaps.developer
    template = goal_templates.get(template_id)
    if template is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "No such goal template.")
    if earlier := template_roadmap(session, developer, template_id):
        return open_roadmap(request, roadmaps, earlier)
    form = {
        "hours_per_week": hours_per_week,
        "target_date": target_date,
        "preferred_format": preferred_format,
        "target_domain": target_domain,
    }
    goal = {
        "template_id": template.id,
        "goal_text": template.name,
        "goal_type": template.goal_type,
        **posted_follow_ups(follow_up_question, follow_up_answer),
    }
    answers = validated_answers(request, roadmaps, today, form, goal)
    if isinstance(answers, HTMLResponse):
        return answers
    assert developer.id is not None  # a stored developer
    roadmap = Roadmap(
        developer_id=developer.id,
        goal_type=template.goal_type,
        goal_text=template.name,
        template_id=template.id,
        **answers.model_dump(),
        targets=[RoadmapTarget(**asdict(target)) for target in template.targets],
        follow_ups=RoadmapFollowUp.storing(
            answered(follow_up_question or [], follow_up_answer or [])
        ),
    )
    try:
        return open_roadmap(request, roadmaps, roadmap)
    except IntegrityError:  # a concurrent request made this template's roadmap first
        session.rollback()
        earlier = template_roadmap(session, developer, template_id)
        if earlier is None:  # some other clash: nothing was stored
            return render_goal_panel(
                request,
                roadmaps,
                today,
                answers=form,
                error=ROADMAPS_CHANGED,
                status_code=status.HTTP_409_CONFLICT,
            )
        return open_roadmap(request, roadmaps, earlier)


BUFFER_ERROR = f"The buffer must be a whole number of weeks from 0 to {MAX_BUFFER_WEEKS}."


def owned_roadmap(roadmaps: Roadmaps, roadmap_id: int) -> Roadmap:
    """A roadmap of this developer; any other id is "not found", even if it exists."""
    roadmap = roadmaps.session.get(Roadmap, roadmap_id)
    if roadmap is None or roadmap.developer_id != roadmaps.developer.id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "No such roadmap.")
    return roadmap


def roadmap_rows(roadmaps: Roadmaps) -> list[RoadmapRow]:
    """The developer's roadmaps, the latest updated first, as they were last planned: the
    list re-plans nothing. Path version ids grow with time, so the latest version with the
    highest id is the latest update; a roadmap never planned counts as its creation."""
    stored = roadmaps.session.exec(
        select(Roadmap).where(Roadmap.developer_id == roadmaps.developer.id)
    ).all()
    planned = [(roadmap, roadmaps.latest_version(roadmap)) for roadmap in stored]

    def updated_order(pair: tuple[Roadmap, PathVersion | None]) -> tuple[int, int]:
        roadmap, latest = pair
        return (latest.id or 0) if latest else 0, roadmap.id or 0

    return [_roadmap_row(*pair) for pair in sorted(planned, key=updated_order, reverse=True)]


def _roadmap_row(roadmap: Roadmap, latest: PathVersion | None) -> RoadmapRow:
    if latest is None:
        return RoadmapRow(roadmap, Progress.of(()), None)
    return RoadmapRow(roadmap, Progress.of(latest.steps), latest.created_at)


def render_gap_view(
    request: Request,
    roadmaps: Roadmaps,
    roadmap: Roadmap,
    today: date,
    *,
    page: bool = False,
    error: str | None = None,
    feedback: EvidenceFeedback | None = None,
    ai_unavailable_reason: str | None = None,
    enriched_version: int | None = None,
    out_of_band: bool = False,
    gap_change: bool = False,
    market_only: bool = False,
    needs_only: bool = False,
    auto_needs: bool = False,
    ask_market: bool = False,
    companies_searched: bool = True,
    error_status: int = status.HTTP_422_UNPROCESSABLE_CONTENT,
) -> HTMLResponse:
    """The roadmap page, or (for HTMX) only its gap view with the path, recomputed from
    stored data: a change since the last view is re-planned into a new path version.

    With an `error`, the view shows it and answers `error_status`; a step's evidence
    `feedback` with errors answers 422. With an `ai_unavailable_reason`, the AI
    unavailable notice is swapped out of band into the page's notice slot; with
    `enriched_version` (this answers the enrichment request of that version number), the
    notice of the goal and the path version is, even if empty.
    With `out_of_band`, the gap view replaces the page's by id, wherever it now is (the
    enrichment answer, #184). With `gap_change`, an HTMX answer shows "What changed" under
    the gap form, where the click was, rather than at the top (#192).

    With `market_only`, the answer holds just the market panel and the step list, swapped
    out of band (the market check changes nothing else, #141); with `needs_only`, the
    product needs panel and the step list, the same way. With `auto_needs`, the product
    needs panel asks for a new ranking by itself when it needs one (as a full page does).
    With `ask_market`, a market panel whose snapshot is missing or out of date asks for a
    new one by itself, as on the page (a change of the target companies, #111). Without
    `companies_searched` (this request's market search failed), every target company says
    it could not be searched.

    A version with enrichment still to do asks for it by itself on a full page, or
    before its first attempt; otherwise it offers a retry, so a failure never loops. Once
    its attempts are used up it does neither, and says that the standard text stays.
    """
    adjustments = roadmaps.adjustments(roadmap)
    gap = roadmaps.gap(roadmap, adjustments)
    version = roadmaps.current_path(roadmap, gap)
    companies = roadmaps.target_companies(roadmap)
    suggestions = roadmaps.market_suggestions(roadmap, gap, companies)
    snapshot = roadmaps.market_snapshot(roadmap)
    needs = roadmaps.product_needs_view(roadmap, gap)
    company_groups = snapshot.searched_company_groups(companies) if snapshot else []
    label = roadmaps.labeller(
        [item.skill for item in (*gap.items, *gap.covered)]
        + [found.skill for found in suggestions if not isinstance(found.skill, NewSkill)]
        + (needs.skills if needs else [])
        + [adjustment.skill for adjustment in adjustments]
        + [step.skill for step in version.steps]
        + [change.skill for change in version.changes]
        + [target.skill for target in roadmap.targets]
        + [
            skill
            for group in company_groups
            for post in group.posts
            for skill in post.skills | post.nice
        ],
    )
    template = get_goal_templates(request).get(roadmap.template_id or "")
    context = roadmap_page_context(
        developer=roadmaps.developer,
        roadmap=roadmap,
        gap=gap,
        adjustments=adjustments,
        version=version,
        attempts=roadmaps.attempts(roadmap),
        version_numbers=roadmaps.version_numbers(roadmap),
        graph=roadmaps.graph,
        goal_template_name=template.name if template else None,
        label=label,
        today=today,
        page=page,
        error=error,
        feedback=feedback,
        ai_unavailable_reason=ai_unavailable_reason,
        enriched_version=enriched_version,
        enrichment_state=roadmaps.enrichment_state(version),
        market_snapshot=snapshot,
        market_posts=roadmaps.market_posts(snapshot) if snapshot else (),
        market_minimum=roadmaps.market_minimum(roadmap),
        market_searchable=roadmaps.market_role(roadmap, get_goal_templates(request)) is not None,
        market_search_on=get_market_search(request) is not None,
        market_suggestions=suggestions,
        product_needs=needs,
        auto_needs=page or auto_needs,
        target_companies=companies,
        company_groups=company_groups,
        ask_market=ask_market,
        companies_searched=companies_searched,
    )
    return templates.TemplateResponse(
        request,
        "roadmap.html"
        if page
        else "partials/market_update.html"
        if market_only
        else "partials/needs_update.html"
        if needs_only
        else "partials/gap_view.html",
        {
            **context,
            "gap_view_oob": out_of_band,
            "changed_under_gap": gap_change and not page,
            **site_header(roadmaps, today, NavItem.ROADMAP if roadmap.is_active else None),
        },
        status_code=error_status
        if error
        else status.HTTP_422_UNPROCESSABLE_CONTENT
        if feedback and feedback.errors
        else status.HTTP_200_OK,
    )


@router.get("/new", response_class=HTMLResponse)
def new_goal(request: Request, roadmaps: CurrentRoadmaps, today: Today) -> HTMLResponse:
    """The goal form, to open another roadmap next to the active one."""
    return templates.TemplateResponse(
        request,
        "new_goal.html",
        {
            "developer": roadmaps.developer,
            **goal_panel(request, roadmaps),
            **site_header(roadmaps, today),
            "choosing": True,
        },
    )


@router.get("/{roadmap_id}", response_class=HTMLResponse)
def show_roadmap(
    request: Request, roadmaps: CurrentRoadmaps, today: Today, roadmap_id: RowId
) -> HTMLResponse:
    roadmap = owned_roadmap(roadmaps, roadmap_id)
    return render_gap_view(request, roadmaps, roadmap, today, page=True)


@router.post("/{roadmap_id}/activation")
def switch_roadmap(request: Request, roadmaps: CurrentRoadmaps, roadmap_id: RowId) -> Response:
    """Make one of the developer's roadmaps the active one and go to it; its page
    re-plans it against the profile as it is now."""
    return open_roadmap(request, roadmaps, owned_roadmap(roadmaps, roadmap_id))


@router.post("/{roadmap_id}/buffer", response_class=HTMLResponse)
def set_buffer(
    request: Request,
    roadmaps: CurrentRoadmaps,
    today: Today,
    roadmap_id: RowId,
    buffer_weeks: Annotated[str, Form()] = "",
) -> HTMLResponse:
    """Set the roadmap's own job-search or launch buffer, in whole weeks (0 to 52)."""
    roadmap = owned_roadmap(roadmaps, roadmap_id)
    if not (
        buffer_weeks.isascii()
        and buffer_weeks.isdecimal()
        and int(buffer_weeks) <= MAX_BUFFER_WEEKS
    ):
        return render_gap_view(request, roadmaps, roadmap, today, error=BUFFER_ERROR)
    roadmap.buffer_weeks = int(buffer_weeks)
    roadmaps.session.add(roadmap)
    roadmaps.session.commit()
    return render_gap_view(request, roadmaps, roadmap, today)


@router.post("/{roadmap_id}/runway/confirm", response_model=None)
def confirm_runway(
    request: Request, roadmaps: CurrentRoadmaps, today: Today, roadmap_id: RowId
) -> Response:
    """Start the same runway duration again from today, from the roadmap page (#131): HTMX
    gets the gap view measured against it; a plain form post goes back to the page."""
    roadmap = owned_roadmap(roadmaps, roadmap_id)
    roadmaps.confirm_runway(today)
    if is_htmx(request):
        return render_gap_view(request, roadmaps, roadmap, today)
    return RedirectResponse(f"/roadmaps/{roadmap.id}", status.HTTP_303_SEE_OTHER)


@router.post("/{roadmap_id}/market-minimum", response_class=HTMLResponse)
def set_market_minimum(
    request: Request,
    roadmaps: CurrentRoadmaps,
    today: Today,
    roadmap_id: RowId,
    minimum: Annotated[str, Form()] = "",
) -> HTMLResponse:
    """Set the fewest job posts the market needs to order this roadmap (10 to 50)."""
    roadmap = owned_roadmap(roadmaps, roadmap_id)
    if not (
        minimum.isascii()
        and minimum.isdecimal()
        and MIN_MINIMUM_SAMPLE <= int(minimum) <= MAX_MINIMUM_SAMPLE
    ):
        return render_gap_view(request, roadmaps, roadmap, today, error=MINIMUM_ERROR)
    roadmap.market_min_posts = int(minimum)
    roadmaps.session.add(roadmap)
    roadmaps.session.commit()
    return render_gap_view(request, roadmaps, roadmap, today)


def render_target_domain(
    request: Request, roadmap: Roadmap, error: str | None = None, *, refresh_market: bool = False
) -> HTMLResponse:
    """The target domain form alone (HTMX), with the `error` if the change was refused. With
    `refresh_market`, it asks for a new market snapshot, as the new domain needs one."""
    return templates.TemplateResponse(
        request,
        "partials/target_domain.html",
        {
            "roadmap": roadmap,
            "target_domain_error": error,
            "refresh_market": refresh_market,
        },
        status_code=status.HTTP_422_UNPROCESSABLE_CONTENT if error else status.HTTP_200_OK,
    )


@router.post("/{roadmap_id}/target-domain", response_model=None)
def set_target_domain(
    request: Request,
    roadmaps: CurrentRoadmaps,
    goal_templates: GoalTemplates,
    today: Today,
    roadmap_id: RowId,
    domain: Annotated[str, Form()] = "",
) -> Response:
    """Set, change or clear (blank) the roadmap's one target domain. It changes no step
    estimate, so the path is not re-planned; the market snapshot, which depends on it, is
    refreshed by the page's own request (D30). HTMX swaps the form; a plain form post is
    redirected back to the roadmap, or gets the whole page with the error (422)."""
    roadmap = owned_roadmap(roadmaps, roadmap_id)
    htmx = is_htmx(request)
    try:
        roadmap.target_domain = optional_domain(domain)
    except ValueError:
        if htmx:
            return render_target_domain(request, roadmap, DOMAIN_ERROR)
        return render_gap_view(request, roadmaps, roadmap, today, page=True, error=DOMAIN_ERROR)
    roadmaps.session.add(roadmap)
    roadmaps.session.commit()
    if htmx:
        snapshot = roadmaps.market_snapshot(roadmap)
        return render_target_domain(
            request,
            roadmap,
            refresh_market=roadmaps.market_role(roadmap, goal_templates) is not None
            and domain_key(snapshot.target_domain or "" if snapshot else "")
            != domain_key(roadmap.target_domain or ""),
        )
    return RedirectResponse(f"/roadmaps/{roadmap_id}", status.HTTP_303_SEE_OTHER)


@router.get("/{roadmap_id}/versions/{number}", response_class=HTMLResponse)
def show_path_version(
    request: Request, roadmaps: CurrentRoadmaps, today: Today, roadmap_id: RowId, number: RowId
) -> HTMLResponse:
    """One path version of the roadmap, read-only: its steps with their statuses then,
    its path diff, and links to the versions either side of it."""
    roadmap = owned_roadmap(roadmaps, roadmap_id)
    version = roadmaps.version(roadmap, number)
    if version is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "No such path version.")
    label = roadmaps.labeller(
        [step.skill for step in version.steps] + [change.skill for change in version.changes]
    )
    numbers = roadmaps.version_numbers(roadmap)
    return templates.TemplateResponse(
        request,
        "path_version.html",
        {
            "developer": roadmaps.developer,
            "roadmap": roadmap,
            "version": version,
            "previous_number": max((n for n in numbers if n < number), default=None),
            "next_number": min((n for n in numbers if n > number), default=None),
            "step_rows": [StepRow(step, label(step.skill), False) for step in version.steps],
            "change_rows": change_rows(version, roadmaps.graph, label),
            **site_header(roadmaps, today),
        },
    )
