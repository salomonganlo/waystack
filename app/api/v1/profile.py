"""JSON API: the developer's skill profile, and the skill graph to pick skills from."""

from typing import Annotated, Self

from fastapi import APIRouter, Query, Response, status
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm.exc import StaleDataError

from app.api.v1.dependencies import ApiDeveloper, ApiRoadmaps
from app.api.v1.problems import (
    API_PREFIX,
    NOT_FOUND,
    PROFILE_CHANGED,
    WRITE_PROBLEMS,
    ProblemError,
    invalid,
    problem_responses,
)
from app.api.v1.schemas import RequestModel, SkillRef
from app.domain.profile import MAX_CUSTOM_NAME, MAX_YEARS, Level, SkillSource
from app.models import ProfileSkill
from app.roadmaps import Roadmaps
from app.skill_profile import (
    ProfileError,
    ProfileRow,
    SkillRating,
    custom_skill_named,
    find_profile_skill,
    graph_skill_id,
    profile_row,
    profile_rows,
    profile_skill_of,
    rate_skill,
    remove_skill,
    skill_options,
    upsert_profile_skill,
)
from app.web import Graph, RowId

router = APIRouter(tags=["Skill profile"])

SKILLS_PATH = "/profile/skills"

Years = Annotated[
    int, Field(strict=True, ge=0, le=MAX_YEARS, description="Whole years of experience.")
]


class Rating(RequestModel):
    """How well the developer knows a skill."""

    model_config = ConfigDict(json_schema_extra={"examples": [{"level": "Advanced", "years": 3}]})

    level: Level
    years: Years

    def as_rating(self) -> SkillRating:
        return SkillRating(level=self.level, years=self.years)


class NewGraphSkill(Rating):
    """A skill of the skill graph to put in the profile."""

    model_config = ConfigDict(
        json_schema_extra={"examples": [{"skill_id": 430, "level": "Advanced", "years": 3}]}
    )

    skill_id: Annotated[int, Field(strict=True, description="Its ID in the skill graph.")]


class NewCustomSkill(Rating):
    """A skill outside the skill graph to put in the profile."""

    model_config = ConfigDict(
        json_schema_extra={"examples": [{"name": "Rust", "level": "Beginner", "years": 1}]}
    )

    name: str = Field(
        description=f"1 to {MAX_CUSTOM_NAME} characters; the name of a graph skill is refused."
    )


class ProfileSkillOut(BaseModel):
    """One skill of the skill profile."""

    id: int = Field(description="The ID of this line of the profile, not of the skill.")
    skill: SkillRef
    level: Level
    years: int
    source: SkillSource = Field(description="Who first added the skill; it never changes.")

    @classmethod
    def of(cls, row: ProfileRow) -> Self:
        return cls(
            id=row.id,
            skill=SkillRef(
                skill_id=row.skill_id, custom_skill_id=row.custom_skill_id, label=row.label
            ),
            level=row.level,
            years=row.years,
            source=row.source,
        )


class ProfileOut(BaseModel):
    """The developer's skill profile, and the roadmap that holds their current goal."""

    display_name: str = Field(examples=["Ada Example"])
    skills: list[ProfileSkillOut]
    active_roadmap_id: int | None = Field(description="None before a goal is chosen.")


class GraphSkill(BaseModel):
    """A skill of the skill graph."""

    skill_id: int = Field(examples=[430])
    label: str = Field(examples=["Python › FastAPI"])


@router.get("/profile", operation_id="get_profile")
def get_profile(roadmaps: ApiRoadmaps) -> ProfileOut:
    """The skill profile, its skills by label."""
    return profile_out(roadmaps)


def profile_out(roadmaps: Roadmaps) -> ProfileOut:
    """The developer's skill profile, as the API answers it."""
    active = roadmaps.active()
    rows = profile_rows(roadmaps.session, roadmaps.graph, roadmaps.developer)
    return ProfileOut(
        display_name=roadmaps.developer.display_name,
        skills=[ProfileSkillOut.of(row) for row in rows],
        active_roadmap_id=active.id if active else None,
    )


ADD_RESPONSES = {
    status.HTTP_200_OK: {
        "model": ProfileSkillOut,
        "description": "The skill was in the profile already: its level and years are updated",
    },
    **problem_responses(*WRITE_PROBLEMS, PROFILE_CHANGED),
}


@router.post(
    SKILLS_PATH,
    operation_id="add_profile_skill",
    status_code=status.HTTP_201_CREATED,
    responses=ADD_RESPONSES,
)
def add_profile_skill(
    roadmaps: ApiRoadmaps, skill: NewGraphSkill, response: Response
) -> ProfileSkillOut:
    """Put a skill of the skill graph in the profile, and re-plan the active roadmap."""
    try:
        skill_id = graph_skill_id(roadmaps.graph, skill.skill_id)
    except ProfileError as exc:
        raise invalid("body.skill_id", str(exc)) from exc
    return _add(roadmaps, response, skill.as_rating(), skill_id=skill_id)


@router.post(
    "/profile/custom-skills",
    operation_id="add_profile_custom_skill",
    status_code=status.HTTP_201_CREATED,
    responses=ADD_RESPONSES,
)
def add_profile_custom_skill(
    roadmaps: ApiRoadmaps, skill: NewCustomSkill, response: Response
) -> ProfileSkillOut:
    """Put a custom skill in the profile, by name, and re-plan the active roadmap."""
    try:
        custom_skill = custom_skill_named(
            roadmaps.session, roadmaps.developer, roadmaps.graph, skill.name
        )
    except ProfileError as exc:
        raise invalid("body.name", str(exc)) from exc
    return _add(roadmaps, response, skill.as_rating(), custom_skill_id=custom_skill.id)


def _add(
    roadmaps: Roadmaps,
    response: Response,
    rating: SkillRating,
    *,
    skill_id: int | None = None,
    custom_skill_id: int | None = None,
) -> ProfileSkillOut:
    session, developer = roadmaps.session, roadmaps.developer
    try:
        added = upsert_profile_skill(
            session, developer, rating, skill_id=skill_id, custom_skill_id=custom_skill_id
        )
    except (IntegrityError, StaleDataError) as exc:  # it was just added, or just removed
        session.rollback()
        raise ProblemError(
            PROFILE_CHANGED, "Another request just changed this skill. Try again."
        ) from exc
    roadmaps.replan_active()
    stored = profile_skill_of(
        session, developer, skill_id=skill_id, custom_skill_id=custom_skill_id
    )
    if stored is None:
        raise ProblemError(PROFILE_CHANGED, "Another request just removed this skill.")
    if added:
        response.headers["Location"] = f"{API_PREFIX}{SKILLS_PATH}/{stored.id}"
    else:
        response.status_code = status.HTTP_200_OK
    return ProfileSkillOut.of(profile_row(roadmaps.graph, stored))


def _own_skill(roadmaps: Roadmaps, profile_skill_id: int) -> ProfileSkill:
    found = find_profile_skill(roadmaps.session, roadmaps.developer, profile_skill_id)
    if found is None:
        raise ProblemError(NOT_FOUND, "No such skill in your profile.")
    return found


@router.put(
    f"{SKILLS_PATH}/{{profile_skill_id}}",
    operation_id="rate_profile_skill",
    responses=problem_responses(*WRITE_PROBLEMS, NOT_FOUND),
)
def rate_profile_skill(
    roadmaps: ApiRoadmaps, profile_skill_id: RowId, rating: Rating
) -> ProfileSkillOut:
    """Change the level and years of a profile skill, and re-plan the active roadmap."""
    profile_skill = _own_skill(roadmaps, profile_skill_id)
    rate_skill(roadmaps, profile_skill, rating.as_rating())
    rated = _own_skill(roadmaps, profile_skill_id)  # a concurrent request may have removed it
    return ProfileSkillOut.of(profile_row(roadmaps.graph, rated))


@router.delete(
    f"{SKILLS_PATH}/{{profile_skill_id}}",
    operation_id="remove_profile_skill",
    status_code=status.HTTP_204_NO_CONTENT,
    responses=problem_responses(*WRITE_PROBLEMS, NOT_FOUND),
)
def remove_profile_skill(roadmaps: ApiRoadmaps, profile_skill_id: RowId) -> None:
    """Remove a skill from the profile, and re-plan the active roadmap."""
    remove_skill(roadmaps, _own_skill(roadmaps, profile_skill_id))


@router.get("/skills", operation_id="search_skills")
def search_skills(
    graph: Graph,
    _developer: ApiDeveloper,
    q: Annotated[str, Query(description="Part of a label, in any case; empty lists all.")] = "",
) -> list[GraphSkill]:
    """The skills of the skill graph whose label contains `q`, by label."""
    return [
        GraphSkill(skill_id=option.id, label=option.label) for option in skill_options(graph, q)
    ]
