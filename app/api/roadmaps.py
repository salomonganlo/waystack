"""Goals and roadmaps: choose a goal template, then see the roadmap's gap."""

from collections.abc import Callable, Iterable, Mapping, Sequence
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
from sqlalchemy import update
from sqlalchemy.exc import IntegrityError
from sqlmodel import Session, col, select

from app.domain.follow_ups import answered
from app.domain.gap import (
    CustomSkillRef,
    Gap,
    GapItem,
    SkillKey,
    TargetSkill,
    compute_gap,
)
from app.domain.path import StepStatus, forecast, plan_path
from app.domain.profile import GoalSource, GoalType, LearningFormat, Level
from app.domain.progress import Progress, next_step
from app.domain.replan import replan
from app.domain.skill_graph import SkillGraph
from app.models import (
    DEFAULT_HOURS_PER_WEEK,
    CustomSkill,
    Developer,
    EvidenceSubmission,
    GapAdjustment,
    PathChange,
    PathVersion,
    ProfileSkill,
    Roadmap,
    RoadmapFollowUp,
    RoadmapTarget,
    Step,
)
from app.web import (
    CurrentDeveloper,
    DbSession,
    GoalTemplates,
    Graph,
    RowId,
    Today,
    get_goal_templates,
    get_skill_graph,
    templates,
)

router = APIRouter(prefix="/roadmaps")


@dataclass(frozen=True, slots=True)
class GapRow:
    """A gap item (or an already covered skill) as the roadmap page shows it."""

    item: GapItem
    label: str


@dataclass(frozen=True, slots=True)
class StepRow:
    """A step of the path as the roadmap page shows it."""

    step: Step
    label: str
    is_next: bool
    attempts: Sequence[EvidenceSubmission] = ()  # newest first


@dataclass(frozen=True, slots=True)
class EvidenceFeedback:
    """What the evidence form of one step shows after a refused submission."""

    step_id: int
    text: str = ""
    link: str = ""
    errors: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class ChangeRow:
    """A line of a path diff as the "What changed" panel shows it."""

    change: PathChange
    label: str
    reason: str


@dataclass(frozen=True, slots=True)
class GoalTargetRow:
    """A target skill of a free-text goal, as the roadmap page lists it."""

    target: RoadmapTarget
    label: str


@dataclass(frozen=True, slots=True)
class AdjustmentRow:
    """A stored gap adjustment as the "Your adjustments" list shows it."""

    adjustment: GapAdjustment
    label: str


@dataclass(frozen=True, slots=True)
class RoadmapRow:
    """A roadmap as the "My roadmaps" list shows it: its latest version's progress, and
    when that version was made (None before the roadmap is first viewed)."""

    roadmap: Roadmap
    progress: Progress
    updated: datetime | None


@dataclass(frozen=True, slots=True)
class ActiveHeader:
    """The active roadmap as every page's header shows it, with its next step's label
    (None when every step is done or it was never planned)."""

    roadmap: Roadmap
    next_label: str | None


def _active_roadmap(session: Session, developer: Developer) -> Roadmap | None:
    return session.exec(
        select(Roadmap).where(Roadmap.developer_id == developer.id, col(Roadmap.is_active))
    ).first()


class RoadmapAnswers(BaseModel):
    """The fixed questions asked when a roadmap is made; validate with `{"today": date}`
    as context, since a target date must lie in the future."""

    hours_per_week: Annotated[int, Field(ge=1, le=60)]
    target_date: Annotated[date | None, BeforeValidator(lambda raw: raw or None)]
    preferred_format: LearningFormat

    @field_validator("target_date")
    @classmethod
    def in_the_future(cls, target_date: date | None, info: ValidationInfo) -> date | None:
        today = cast(dict[str, date], info.context)["today"]
        if target_date is not None and target_date <= today:
            raise ValueError("not in the future")
        return target_date


ANSWER_ERRORS = {
    "hours_per_week": "Hours per week must be a whole number from 1 to 60.",
    "target_date": "The target date must be a date in the future.",
    "preferred_format": "Choose a preferred format: video, reading or hands-on.",
}

ROADMAPS_CHANGED = "Your roadmaps changed meanwhile. Choose your goal again."

DEFAULT_ANSWERS = {
    "hours_per_week": str(DEFAULT_HOURS_PER_WEEK),
    "target_date": "",
    "preferred_format": LearningFormat.HANDS_ON.value,
}


def goal_panel(
    request: Request,
    session: Session,
    developer: Developer,
    *,
    answers: dict[str, str] | None = None,
    error: str | None = None,
    notice: str | None = None,
) -> dict[str, Any]:
    """Context for the goal panel of the profile page: the active roadmap, or the templates
    and the free-text goal with the roadmap questions (the posted `answers`, and an `error`
    when refused or a `notice` when the goal needs a template)."""
    return {
        "active_roadmap": _active_roadmap(session, developer),
        "roadmap_rows": roadmap_rows(session, developer),
        "goal_templates": get_goal_templates(request),
        "answers": answers or DEFAULT_ANSWERS,
        "formats": list(LearningFormat),
        "goal_types": list(GoalType),
        "goal_error": error,
        "goal_notice": notice,
    }


def profile_levels(session: Session, developer: Developer) -> dict[SkillKey, Level]:
    profile_skills = session.exec(
        select(ProfileSkill).where(ProfileSkill.developer_id == developer.id)
    ).all()
    return {_profile_key(ps): ps.level for ps in profile_skills}


def _profile_key(profile_skill: ProfileSkill) -> SkillKey:
    if profile_skill.skill_id is not None:
        return profile_skill.skill_id
    assert profile_skill.custom_skill_id is not None  # a row is a graph or a custom skill
    return CustomSkillRef(profile_skill.custom_skill_id)


def _custom_names(session: Session, skills: Iterable[SkillKey]) -> dict[CustomSkillRef, str]:
    """The names of the custom skills among `skills`, read in one query."""
    custom_ids = {skill.id for skill in skills if isinstance(skill, CustomSkillRef)}
    return {
        CustomSkillRef(custom_skill_id): name
        for custom_skill_id, name in session.exec(
            select(CustomSkill.id, CustomSkill.name).where(col(CustomSkill.id).in_(custom_ids))
        ).all()
        if custom_skill_id is not None
    }


def labeller(
    session: Session, graph: SkillGraph, skills: Iterable[SkillKey]
) -> Callable[[SkillKey], str]:
    """Names `skills`: a graph skill with its parent path, a custom skill by its name."""
    custom_names = _custom_names(session, skills)

    def label(skill: SkillKey) -> str:
        if isinstance(skill, CustomSkillRef):
            return custom_names[skill]
        return graph.path_label(skill)

    return label


def skill_label(session: Session, graph: SkillGraph, step: Step) -> str:
    """The step's skill name: a graph skill with its parent path, or a custom skill."""
    return labeller(session, graph, [step.skill])(step.skill)


def validated_answers(
    request: Request, session: Session, developer: Developer, form: dict[str, str], today: date
) -> RoadmapAnswers | HTMLResponse:
    """The valid roadmap answers of `form`, or the goal panel with the error (422)."""
    try:
        return RoadmapAnswers.model_validate(form, context={"today": today})
    except ValidationError as exc:
        error = " ".join(dict.fromkeys(ANSWER_ERRORS[str(e["loc"][0])] for e in exc.errors()))
        return render_goal_panel(
            request,
            session,
            developer,
            answers=form,
            error=error,
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
        )


def render_goal_panel(
    request: Request,
    session: Session,
    developer: Developer,
    *,
    status_code: int = status.HTTP_200_OK,
    ai_unavailable_reason: str | None = None,
    **context: Any,
) -> HTMLResponse:
    """The goal panel alone for HTMX, with an `ai_unavailable_reason` the AI unavailable
    notice too, swapped out of band into the page's notice slot; a plain form post gets the
    whole new-goal page, which shows the notice in its own slot."""
    htmx = bool(request.headers.get("HX-Request"))
    context = {
        **goal_panel(request, session, developer, **context),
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
            "developer": developer,
            **active_header(session, get_skill_graph(request), developer),
        },
        status_code=status_code,
    )


def open_roadmap(request: Request, session: Session, roadmap: Roadmap) -> Response:
    """Make `roadmap` (new or stored) the developer's one active roadmap and go to it: a
    redirect, as HTMX or a browser wants. The others stay as they are, only inactive."""
    session.exec(
        update(Roadmap)
        .where(col(Roadmap.developer_id) == roadmap.developer_id, col(Roadmap.is_active))
        .values(is_active=False)
    )
    roadmap.is_active = True
    session.add(roadmap)
    session.commit()
    location = f"/roadmaps/{roadmap.id}"
    if request.headers.get("HX-Request"):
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
    session: DbSession,
    goal_templates: GoalTemplates,
    developer: CurrentDeveloper,
    today: Today,
    template_id: Annotated[str, Form()],
    hours_per_week: Annotated[str, Form()] = DEFAULT_ANSWERS["hours_per_week"],
    target_date: Annotated[str, Form()] = DEFAULT_ANSWERS["target_date"],
    preferred_format: Annotated[str, Form()] = DEFAULT_ANSWERS["preferred_format"],
    follow_up_question: Annotated[list[str] | None, Form()] = None,
    follow_up_answer: Annotated[list[str] | None, Form()] = None,
) -> Response:
    """Open a roadmap for a goal template, with the answered follow-up questions, or reopen
    the earlier roadmap of that template; answer HTMX with a redirect, or the goal panel
    with an error (422) when an answer is refused or (409) when the roadmaps changed meanwhile."""
    template = goal_templates.get(template_id)
    if template is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "No such goal template.")
    if earlier := template_roadmap(session, developer, template_id):
        return open_roadmap(request, session, earlier)
    form = {
        "hours_per_week": hours_per_week,
        "target_date": target_date,
        "preferred_format": preferred_format,
    }
    answers = validated_answers(request, session, developer, form, today)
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
        return open_roadmap(request, session, roadmap)
    except IntegrityError:  # a concurrent request made this template's roadmap first
        session.rollback()
        earlier = template_roadmap(session, developer, template_id)
        if earlier is None:  # some other clash: nothing was stored
            return render_goal_panel(
                request,
                session,
                developer,
                answers=form,
                error=ROADMAPS_CHANGED,
                status_code=status.HTTP_409_CONFLICT,
            )
        return open_roadmap(request, session, earlier)


def owned_roadmap(session: Session, developer: Developer, roadmap_id: int) -> Roadmap:
    """A roadmap of this developer; any other id is "not found", even if it exists."""
    roadmap = session.get(Roadmap, roadmap_id)
    if roadmap is None or roadmap.developer_id != developer.id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "No such roadmap.")
    return roadmap


def _adjustments(session: Session, roadmap: Roadmap) -> list[GapAdjustment]:
    """The roadmap's gap adjustments in creation order."""
    return list(
        session.exec(
            select(GapAdjustment)
            .where(GapAdjustment.roadmap_id == roadmap.id)
            .order_by(col(GapAdjustment.created_at), col(GapAdjustment.id))
        ).all()
    )


def roadmap_gap(
    session: Session,
    graph: SkillGraph,
    developer: Developer,
    roadmap: Roadmap,
    adjustments: Sequence[GapAdjustment] | None = None,
) -> Gap:
    """The roadmap's gap now: its targets against the profile, after its adjustments."""
    if adjustments is None:
        adjustments = _adjustments(session, roadmap)
    return compute_gap(
        (TargetSkill(t.skill, t.level, t.priority) for t in roadmap.targets),
        profile_levels(session, developer),
        graph,
        [adjustment.as_adjustment() for adjustment in adjustments],
    )


def replanned(
    session: Session,
    graph: SkillGraph,
    roadmap: Roadmap,
    gap: Gap,
    *,
    based_on: PathVersion | None = None,
    done: Mapping[int, StepStatus] | None = None,
) -> PathVersion | None:
    """Re-plan the roadmap against `gap`, with the latest version's steps at the positions
    in `done` completed now: the new path version, stored with its path diff, or the
    latest one when nothing changed. Version 1 is made on first use.

    None, with the session rolled back, when the latest version is no longer `based_on`
    (the version the caller checked) or a concurrent request stored the next version
    first: the unique version number is the check, so whichever commits first wins and
    the other was planned from a stale version.
    """
    assert roadmap.id is not None  # a stored roadmap
    planned = plan_path(
        gap,
        graph,
        _custom_names(session, (item.skill for item in gap.items)),
        hours_per_week=roadmap.hours_per_week,
    )
    latest = latest_version(session, roadmap)
    if based_on is not None and (latest is None or latest.id != based_on.id):
        session.rollback()
        return None
    if latest is None:
        version = PathVersion(
            roadmap_id=roadmap.id, number=1, steps=[Step.planned(step) for step in planned]
        )
    else:
        previous = [step.as_version_step() for step in latest.steps]
        result = replan(previous, planned, gap, graph, done=done)
        if result is None:
            return latest
        before = {
            (step.skill, step.current_level, step.target_level): step for step in latest.steps
        }
        steps = [Step.planned(step.planned, step.status) for step in result.steps]
        for step in steps:
            if carried := before.get((step.skill, step.current_level, step.target_level)):
                step.carry_enrichment(carried)
        version = PathVersion(
            roadmap_id=roadmap.id,
            number=latest.number + 1,
            steps=steps,
            changes=[
                PathChange.storing(position, change)
                for position, change in enumerate(result.changes, start=1)
            ],
        )
    session.add(version)
    try:
        session.commit()
    except IntegrityError:
        session.rollback()
        return None
    session.refresh(version)
    return version


def current_path(session: Session, graph: SkillGraph, roadmap: Roadmap, gap: Gap) -> PathVersion:
    """The roadmap's latest path version, re-planned against `gap` first."""
    version = replanned(session, graph, roadmap, gap)
    if version is None:  # a concurrent request stored the next version first: use theirs
        version = latest_version(session, roadmap)
        assert version is not None  # stored by that request
    return version


def replan_active_roadmap(session: Session, graph: SkillGraph, developer: Developer) -> None:
    """Re-plan the developer's active roadmap after a profile change; the others re-plan
    when next viewed."""
    if roadmap := _active_roadmap(session, developer):
        current_path(session, graph, roadmap, roadmap_gap(session, graph, developer, roadmap))


def active_header(
    session: Session, graph: SkillGraph, developer: Developer
) -> dict[str, ActiveHeader | None]:
    """Context for the header: the active roadmap and its next step as last planned."""
    roadmap = _active_roadmap(session, developer)
    if roadmap is None:
        return {"active_header": None}
    latest = latest_version(session, roadmap)
    upcoming = next_step(latest.steps) if latest else None
    next_label = labeller(session, graph, [upcoming.skill])(upcoming.skill) if upcoming else None
    return {"active_header": ActiveHeader(roadmap, next_label)}


def roadmap_rows(session: Session, developer: Developer) -> list[RoadmapRow]:
    """The developer's roadmaps, the latest updated first, as they were last planned: the
    list re-plans nothing. Path version ids grow with time, so the latest version with the
    highest id is the latest update; a roadmap never planned counts as its creation."""
    roadmaps = session.exec(select(Roadmap).where(Roadmap.developer_id == developer.id)).all()
    planned = [(roadmap, latest_version(session, roadmap)) for roadmap in roadmaps]

    def updated_order(pair: tuple[Roadmap, PathVersion | None]) -> tuple[int, int]:
        roadmap, latest = pair
        return (latest.id or 0) if latest else 0, roadmap.id or 0

    return [_roadmap_row(*pair) for pair in sorted(planned, key=updated_order, reverse=True)]


def _roadmap_row(roadmap: Roadmap, latest: PathVersion | None) -> RoadmapRow:
    if latest is None:
        return RoadmapRow(roadmap, Progress.of(()), None)
    return RoadmapRow(roadmap, Progress.of(latest.steps), latest.created_at)


def path_version(session: Session, roadmap: Roadmap, number: int) -> PathVersion | None:
    return session.exec(
        select(PathVersion).where(
            PathVersion.roadmap_id == roadmap.id, PathVersion.number == number
        )
    ).one_or_none()


def latest_version(session: Session, roadmap: Roadmap) -> PathVersion | None:
    return session.exec(
        select(PathVersion)
        .where(PathVersion.roadmap_id == roadmap.id)
        .order_by(col(PathVersion.number).desc())
    ).first()


def _attempts(session: Session, roadmap: Roadmap) -> dict[SkillKey, list[EvidenceSubmission]]:
    """The roadmap's evidence attempts by skill, newest first."""
    attempts: dict[SkillKey, list[EvidenceSubmission]] = {}
    for attempt in session.exec(
        select(EvidenceSubmission)
        .where(EvidenceSubmission.roadmap_id == roadmap.id)
        .order_by(col(EvidenceSubmission.created_at).desc(), col(EvidenceSubmission.id).desc())
    ):
        attempts.setdefault(attempt.skill, []).append(attempt)
    return attempts


def render_gap_view(
    request: Request,
    session: Session,
    graph: SkillGraph,
    developer: Developer,
    roadmap: Roadmap,
    today: date,
    *,
    page: bool = False,
    error: str | None = None,
    feedback: EvidenceFeedback | None = None,
    ai_unavailable_reason: str | None = None,
    enrichment_notice: bool = False,
    error_status: int = status.HTTP_422_UNPROCESSABLE_CONTENT,
) -> HTMLResponse:
    """The roadmap page, or (for HTMX) only its gap view with the path, recomputed from
    stored data: a change since the last view is re-planned into a new path version.

    With an `error`, the view shows it and answers `error_status`; a step's evidence
    `feedback` with errors answers 422. With an `ai_unavailable_reason`, the AI
    unavailable notice is swapped out of band into the page's notice slot; with
    `enrichment_notice`, the notice of the goal and the path version is, even if empty.

    A version with enrichment still to do asks for it by itself on a full page, or
    before its first attempt; otherwise it offers a retry, so a failure never loops.
    """
    adjustments = _adjustments(session, roadmap)
    gap = roadmap_gap(session, graph, developer, roadmap, adjustments)
    version = current_path(session, graph, roadmap, gap)
    steps = version.steps
    label = labeller(
        session,
        graph,
        [item.skill for item in (*gap.items, *gap.covered)]
        + [adjustment.skill for adjustment in adjustments]
        + [step.skill for step in steps]
        + [change.skill for change in version.changes]
        + [target.skill for target in roadmap.targets],
    )
    upcoming = next_step(steps)
    attempts = _attempts(session, roadmap)

    def rows(items: tuple[GapItem, ...]) -> list[GapRow]:
        return [GapRow(item, label(item.skill)) for item in items]

    return templates.TemplateResponse(
        request,
        "roadmap.html" if page else "partials/gap_view.html",
        {
            "developer": developer,
            "roadmap": roadmap,
            "gap_rows": rows(gap.items),
            "covered_rows": rows(gap.covered),
            "excluded": [(skill, label(skill)) for skill in gap.excluded],
            "adjustments": [
                AdjustmentRow(adjustment, label(adjustment.skill)) for adjustment in adjustments
            ],
            "step_rows": [
                StepRow(step, label(step.skill), step is upcoming, attempts.get(step.skill, ()))
                for step in steps
            ],
            "progress": Progress.of(steps),
            "version": version,
            "change_rows": change_rows(version, graph, label),
            "upcoming_step": upcoming,
            "next_label": label(upcoming.skill) if upcoming else None,
            "version_numbers": _version_numbers(session, roadmap),
            **_goal_source_context(request, roadmap, label),
            "forecast": forecast(
                sum(step.estimate_hours for step in steps if not step.is_done),
                roadmap.hours_per_week,
                today,
                roadmap.target_date,
            ),
            "levels": list(Level),
            "skill_names": sorted({skill.name for skill in graph}, key=str.casefold),
            "error": error,
            **({"roadmap_rows": roadmap_rows(session, developer)} if page else {}),
            **active_header(session, graph, developer),
            "header_oob": not page,
            "ai_notice_oob": enrichment_notice,
            "feedback": feedback,
            **(_page_notice(roadmap, version) if page or enrichment_notice else {}),
            "auto_enrich": page or version.enrichment_attempts == 0,
            **(
                {
                    "ai_unavailable": True,
                    "ai_unavailable_reason": ai_unavailable_reason,
                    "ai_notice_oob": True,
                }
                if ai_unavailable_reason
                else {}
            ),
        },
        status_code=error_status
        if error
        else status.HTTP_422_UNPROCESSABLE_CONTENT
        if feedback and feedback.errors
        else status.HTTP_200_OK,
    )


def _page_notice(roadmap: Roadmap, version: PathVersion) -> dict[str, Any]:
    """The notice for the goal (a free-text goal matched to a template) and the parts of
    the version's enrichment that fell back; empty when none did."""
    goal_fell_back = roadmap.goal_source is GoalSource.FALLBACK
    goal_reason = roadmap.ai_unavailable_reason if goal_fell_back else None
    reasons = dict.fromkeys(r for r in (goal_reason, version.ai_unavailable_reason) if r)
    return {
        "ai_unavailable": goal_fell_back or bool(reasons),
        "ai_unavailable_reason": "; ".join(reasons) or None,
    }


def change_rows(
    version: PathVersion, graph: SkillGraph, label: Callable[[SkillKey], str]
) -> list[ChangeRow]:
    """The version's path diff, each line with its skill's label and its reason in words."""
    return [
        ChangeRow(
            change,
            label(change.skill),
            change.reason
            if change.implied_for is None
            else f"{change.reason} {graph[change.implied_for].name}",
        )
        for change in version.changes
    ]


def _version_numbers(session: Session, roadmap: Roadmap) -> list[int]:
    """The numbers of the roadmap's path versions, latest first."""
    return list(
        session.exec(
            select(PathVersion.number)
            .where(PathVersion.roadmap_id == roadmap.id)
            .order_by(col(PathVersion.number).desc())
        ).all()
    )


def _goal_source_context(
    request: Request, roadmap: Roadmap, label: Callable[[SkillKey], str]
) -> dict[str, Any]:
    """Where a free-text goal's targets came from: the AI, or (with the AI unavailable
    notice) the closest goal template. A goal template's roadmap shows neither."""
    if roadmap.goal_source is GoalSource.TEMPLATE:
        return {}
    template = get_goal_templates(request).get(roadmap.template_id or "")
    return {
        "goal_target_rows": [GoalTargetRow(t, label(t.skill)) for t in roadmap.targets],
        "goal_template_name": template.name if template else None,
        "ai_unavailable": roadmap.goal_source is GoalSource.FALLBACK,
        "ai_unavailable_reason": roadmap.ai_unavailable_reason,
    }


@router.get("/new", response_class=HTMLResponse)
def new_goal(
    request: Request, session: DbSession, graph: Graph, developer: CurrentDeveloper
) -> HTMLResponse:
    """The goal form, to open another roadmap next to the active one."""
    return templates.TemplateResponse(
        request,
        "new_goal.html",
        {
            "developer": developer,
            **goal_panel(request, session, developer),
            **active_header(session, graph, developer),
            "choosing": True,
        },
    )


@router.get("/{roadmap_id}", response_class=HTMLResponse)
def show_roadmap(
    request: Request,
    session: DbSession,
    graph: Graph,
    developer: CurrentDeveloper,
    today: Today,
    roadmap_id: RowId,
) -> HTMLResponse:
    roadmap = owned_roadmap(session, developer, roadmap_id)
    return render_gap_view(request, session, graph, developer, roadmap, today, page=True)


@router.post("/{roadmap_id}/activation")
def switch_roadmap(
    request: Request, session: DbSession, developer: CurrentDeveloper, roadmap_id: RowId
) -> Response:
    """Make one of the developer's roadmaps the active one and go to it; its page
    re-plans it against the profile as it is now."""
    return open_roadmap(request, session, owned_roadmap(session, developer, roadmap_id))


@router.get("/{roadmap_id}/versions/{number}", response_class=HTMLResponse)
def show_path_version(
    request: Request,
    session: DbSession,
    graph: Graph,
    developer: CurrentDeveloper,
    roadmap_id: RowId,
    number: RowId,
) -> HTMLResponse:
    """One path version of the roadmap, read-only: its steps with their statuses then,
    and its path diff."""
    roadmap = owned_roadmap(session, developer, roadmap_id)
    version = path_version(session, roadmap, number)
    if version is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "No such path version.")
    label = labeller(
        session,
        graph,
        [step.skill for step in version.steps] + [change.skill for change in version.changes],
    )
    return templates.TemplateResponse(
        request,
        "path_version.html",
        {
            "developer": developer,
            "roadmap": roadmap,
            "version": version,
            "step_rows": [StepRow(step, label(step.skill), False) for step in version.steps],
            "change_rows": change_rows(version, graph, label),
            **active_header(session, graph, developer),
        },
    )
