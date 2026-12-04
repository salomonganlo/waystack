"""Goals and roadmaps: choose a goal template, then see the roadmap's gap."""

from collections.abc import Callable, Iterable, Sequence
from dataclasses import asdict, dataclass
from datetime import date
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

from app.domain.gap import (
    CustomSkillRef,
    Gap,
    GapItem,
    SkillKey,
    TargetSkill,
    compute_gap,
)
from app.domain.path import PlannedStep, forecast, plan_path
from app.domain.profile import LearningFormat, Level
from app.domain.skill_graph import SkillGraph
from app.models import (
    DEFAULT_HOURS_PER_WEEK,
    CustomSkill,
    Developer,
    GapAdjustment,
    PathVersion,
    ProfileSkill,
    Roadmap,
    RoadmapTarget,
    Step,
)
from app.web import (
    CurrentDeveloper,
    DbSession,
    GoalTemplates,
    Graph,
    Today,
    get_goal_templates,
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


@dataclass(frozen=True, slots=True)
class AdjustmentRow:
    """A stored gap adjustment as the "Your adjustments" list shows it."""

    adjustment: GapAdjustment
    label: str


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
) -> dict[str, Any]:
    """Context for the goal panel of the profile page: the active roadmap, or the templates
    with the roadmap questions (the posted `answers` and an `error` when refused)."""
    return {
        "active_roadmap": _active_roadmap(session, developer),
        "goal_templates": get_goal_templates(request),
        "answers": answers or DEFAULT_ANSWERS,
        "formats": list(LearningFormat),
        "goal_error": error,
    }


def _profile_levels(session: Session, developer: Developer) -> dict[SkillKey, Level]:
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


def _labeller(
    session: Session, graph: SkillGraph, skills: Iterable[SkillKey]
) -> Callable[[SkillKey], str]:
    """Names `skills`: a graph skill with its parent path, a custom skill by its name."""
    custom_names = _custom_names(session, skills)

    def label(skill: SkillKey) -> str:
        if isinstance(skill, CustomSkillRef):
            return custom_names[skill]
        return graph.path_label(skill)

    return label


@router.post("")
async def choose_goal_template(
    request: Request,
    session: DbSession,
    goal_templates: GoalTemplates,
    developer: CurrentDeveloper,
    today: Today,
    template_id: Annotated[str, Form()],
    hours_per_week: Annotated[str, Form()] = DEFAULT_ANSWERS["hours_per_week"],
    target_date: Annotated[str, Form()] = DEFAULT_ANSWERS["target_date"],
    preferred_format: Annotated[str, Form()] = DEFAULT_ANSWERS["preferred_format"],
) -> Response:
    """Open a roadmap for a goal template; answer HTMX with a redirect, or the goal panel
    with an error (422) when an answer is refused."""
    template = goal_templates.get(template_id)
    if template is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "No such goal template.")
    form = {
        "hours_per_week": hours_per_week,
        "target_date": target_date,
        "preferred_format": preferred_format,
    }
    try:
        answers = RoadmapAnswers.model_validate(form, context={"today": today})
    except ValidationError as exc:
        error = " ".join(dict.fromkeys(ANSWER_ERRORS[str(e["loc"][0])] for e in exc.errors()))
        return templates.TemplateResponse(
            request,
            "partials/goal_panel.html",
            goal_panel(request, session, developer, answers=form, error=error),
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
        )
    # Switching goals with a roadmap in place is the "multiple roadmaps" ticket.
    already = HTTPException(status.HTTP_409_CONFLICT, "You already have a roadmap.")
    if _active_roadmap(session, developer) is not None:
        raise already
    assert developer.id is not None  # a stored developer
    roadmap = Roadmap(
        developer_id=developer.id,
        goal_type=template.goal_type,
        goal_text=template.name,
        template_id=template.id,
        **answers.model_dump(),
        targets=[RoadmapTarget(**asdict(target)) for target in template.targets],
    )
    session.add(roadmap)
    try:
        session.commit()
    except IntegrityError as exc:  # a concurrent request opened the active roadmap first
        session.rollback()
        raise already from exc
    location = f"/roadmaps/{roadmap.id}"
    if request.headers.get("HX-Request"):
        return Response(headers={"HX-Redirect": location})
    return RedirectResponse(location, status_code=status.HTTP_303_SEE_OTHER)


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
        (TargetSkill(t.skill_id, t.level, t.priority) for t in roadmap.targets),
        _profile_levels(session, developer),
        graph,
        [adjustment.as_adjustment() for adjustment in adjustments],
    )


def current_path(session: Session, graph: SkillGraph, roadmap: Roadmap, gap: Gap) -> PathVersion:
    """The roadmap's path version, planned from `gap`.

    Version 1 is made on first use, and rebuilt in place while none of its steps is done
    so that gap and profile changes show at once. Re-plans into new versions come later.
    """
    assert roadmap.id is not None  # a stored roadmap
    planned = plan_path(
        gap,
        graph,
        _custom_names(session, (item.skill for item in gap.items)),
        hours_per_week=roadmap.hours_per_week,
    )
    version = _latest_version(session, roadmap)
    if version is None:
        version = PathVersion(roadmap_id=roadmap.id, number=1)
    elif any(step.is_done for step in version.steps) or _same_steps(version.steps, planned):
        return version
    try:
        _store_steps(session, version, planned)
    except IntegrityError:  # a concurrent request stored version 1 first: use theirs
        session.rollback()
        version = _latest_version(session, roadmap)
        assert version is not None  # stored by that request
    return version


def _latest_version(session: Session, roadmap: Roadmap) -> PathVersion | None:
    return session.exec(
        select(PathVersion)
        .where(PathVersion.roadmap_id == roadmap.id)
        .order_by(col(PathVersion.number).desc())
    ).first()


def _store_steps(session: Session, version: PathVersion, planned: Sequence[PlannedStep]) -> None:
    """Replace the version's steps with the planned ones (storing the version if new)."""
    if version.steps:
        version.steps.clear()
        session.flush()  # delete the old steps before their positions are reused
    version.steps = [Step.planned(step) for step in planned]
    session.add(version)
    session.commit()
    session.refresh(version)


def _same_steps(stored: Sequence[Step], planned: Sequence[PlannedStep]) -> bool:
    return [step.as_planned() for step in stored] == list(planned)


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
) -> HTMLResponse:
    """The roadmap page, or (for HTMX) only its gap view with the path, recomputed from
    stored data.

    With an `error`, the view shows it and answers 422.
    """
    adjustments = _adjustments(session, roadmap)
    gap = roadmap_gap(session, graph, developer, roadmap, adjustments)
    steps = current_path(session, graph, roadmap, gap).steps
    label = _labeller(
        session,
        graph,
        [item.skill for item in (*gap.items, *gap.covered)]
        + [adjustment.skill for adjustment in adjustments]
        + [step.skill for step in steps],
    )
    next_step = next((step for step in steps if not step.is_done), None)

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
            "step_rows": [StepRow(step, label(step.skill), step is next_step) for step in steps],
            "forecast": forecast(
                sum(step.estimate_hours for step in steps if not step.is_done),
                roadmap.hours_per_week,
                today,
                roadmap.target_date,
            ),
            "levels": list(Level),
            "skill_names": sorted({skill.name for skill in graph}, key=str.casefold),
            "error": error,
        },
        status_code=status.HTTP_422_UNPROCESSABLE_CONTENT if error else status.HTTP_200_OK,
    )


@router.get("/{roadmap_id}", response_class=HTMLResponse)
async def show_roadmap(
    request: Request,
    session: DbSession,
    graph: Graph,
    developer: CurrentDeveloper,
    today: Today,
    roadmap_id: int,
) -> HTMLResponse:
    roadmap = owned_roadmap(session, developer, roadmap_id)
    return render_gap_view(request, session, graph, developer, roadmap, today, page=True)
