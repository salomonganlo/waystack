"""The skill profile: a developer's graph skills and custom skills, each with level and years.

The application logic that the pages and the JSON API share. A refused change raises
`ProfileError` with the message to show.
"""

from dataclasses import dataclass
from typing import Annotated

from pydantic import BaseModel, Field, TypeAdapter, ValidationError
from sqlalchemy.orm.exc import StaleDataError
from sqlmodel import Session, select

from app.db import insert_into
from app.domain.profile import (
    MAX_CUSTOM_NAME,
    MAX_YEARS,
    YEARS_ERROR,
    Level,
    RatedSkill,
    SkillSource,
    years_input,
)
from app.domain.skill_graph import SkillGraph, skill_name_key
from app.models import CustomSkill, Developer, ProfileSkill
from app.roadmaps import Roadmaps


class SkillRating(BaseModel):
    level: Level
    years: Annotated[int, Field(strict=True, ge=0, le=MAX_YEARS)]


RATING_ERRORS = {
    "level": "Choose a level: Beginner, Intermediate, Advanced or Expert.",
    "years": YEARS_ERROR,
}


class ProfileError(Exception):
    """A change to the skill profile that is refused, with the message to show."""


@dataclass(frozen=True, slots=True)
class ProfileRow:
    id: int
    label: str
    level: Level
    years: int
    source: SkillSource
    skill_id: int | None
    custom_skill_id: int | None

    @property
    def is_custom(self) -> bool:
        return self.custom_skill_id is not None


@dataclass(frozen=True, slots=True)
class SkillOption:
    id: int
    label: str


def skill_options(graph: SkillGraph, query: str = "") -> list[SkillOption]:
    needle = query.strip().casefold()
    options = (SkillOption(skill.id, graph.path_label(skill.id)) for skill in graph)
    return sorted(
        (option for option in options if needle in option.label.casefold()),
        key=lambda option: option.label.casefold(),
    )


def profile_row(graph: SkillGraph, profile_skill: ProfileSkill) -> ProfileRow:
    custom_skill = profile_skill.custom_skill
    return ProfileRow(
        id=profile_skill.id or 0,
        label=custom_skill.name if custom_skill else graph.path_label(profile_skill.skill_id or 0),
        level=profile_skill.level,
        years=profile_skill.years,
        source=profile_skill.source,
        skill_id=profile_skill.skill_id,
        custom_skill_id=profile_skill.custom_skill_id,
    )


def profile_rows(session: Session, graph: SkillGraph, developer: Developer) -> list[ProfileRow]:
    """The developer's skill profile, by label."""
    profile_skills = session.exec(
        select(ProfileSkill).where(ProfileSkill.developer_id == developer.id)
    ).all()
    rows = [profile_row(graph, profile_skill) for profile_skill in profile_skills]
    return sorted(rows, key=lambda row: row.label.casefold())


def rated_profile(roadmaps: Roadmaps) -> tuple[RatedSkill, ...]:
    """The developer's skill profile as the prompts read it, by name."""
    return tuple(
        RatedSkill(row.label, row.level, row.years)
        for row in profile_rows(roadmaps.session, roadmaps.graph, roadmaps.developer)
    )


def parse_rating(level: str, years: str) -> SkillRating:
    # A strict int refuses text, so only plain digits are converted (see `years_input`).
    try:
        return SkillRating.model_validate({"level": level, "years": years_input(years)})
    except ValidationError as exc:
        raise ProfileError(RATING_ERRORS[str(exc.errors()[0]["loc"][0])]) from exc


# Pydantic int: refuses non-ASCII digits that int() would read (int("٣") == 3).
SKILL_ID = TypeAdapter(int)
NOT_IN_GRAPH = "That skill is not in the skill graph: add it as a custom skill."


def graph_skill_id(graph: SkillGraph, raw_id: str | int) -> int:
    """The posted id of a skill in the graph; anything else, malformed or unknown, is refused."""
    try:
        skill_id = SKILL_ID.validate_python(raw_id)
    except ValidationError as exc:
        raise ProfileError(NOT_IN_GRAPH) from exc
    if skill_id not in graph:
        raise ProfileError(NOT_IN_GRAPH)
    return skill_id


def checked_custom_name(graph: SkillGraph, name: str) -> str:
    """The custom skill name with its whitespace collapsed; a blank, too long or graph name
    is refused."""
    name = " ".join(name.split())
    if not name:
        raise ProfileError("Enter the name of the custom skill.")
    if len(name) > MAX_CUSTOM_NAME:
        raise ProfileError(f"A skill name has at most {MAX_CUSTOM_NAME} characters.")
    if graph_skill := graph.find_by_name(name):
        raise ProfileError(
            f"{graph_skill.name} is in the skill graph as {graph.path_label(graph_skill.id)}:"
            " add it from the skill graph instead."
        )
    return name


def find_custom_skill(session: Session, developer: Developer, name: str) -> CustomSkill | None:
    """The developer's own custom skill with this name's `skill_name_key`, if any."""
    return session.exec(
        select(CustomSkill).where(
            CustomSkill.developer_id == developer.id,
            CustomSkill.name_key == skill_name_key(name),
        )
    ).one_or_none()


def custom_skill_named(
    session: Session, developer: Developer, graph: SkillGraph, name: str
) -> CustomSkill:
    """The developer's custom skill with this name's `skill_name_key`, created if new.

    Graph skill names are refused.
    """
    name = checked_custom_name(graph, name)
    # ON CONFLICT DO NOTHING: when another request of theirs stored the key first, that row is
    # reused. A clash on the id is skipped too, and then no row has the key.
    session.exec(
        insert_into(session, CustomSkill)
        .values(developer_id=developer.id, name=name, name_key=skill_name_key(name))
        .on_conflict_do_nothing()
    )
    stored = find_custom_skill(session, developer, name)
    if stored is None:
        raise RuntimeError("a custom skill was not stored: is its id sequence behind the table?")
    return stored


def profile_skill_of(
    session: Session,
    developer: Developer,
    *,
    skill_id: int | None = None,
    custom_skill_id: int | None = None,
) -> ProfileSkill | None:
    """The developer's profile row for this graph skill (or custom skill), if any."""
    same_skill = (
        ProfileSkill.skill_id == skill_id
        if skill_id is not None
        else ProfileSkill.custom_skill_id == custom_skill_id
    )
    return session.exec(
        select(ProfileSkill).where(ProfileSkill.developer_id == developer.id, same_skill)
    ).first()


def upsert_profile_skill(
    session: Session,
    developer: Developer,
    rating: SkillRating,
    *,
    skill_id: int | None = None,
    custom_skill_id: int | None = None,
    source: SkillSource = SkillSource.MANUAL,
) -> bool:
    """Add a skill to the profile (True), or update its level and years when the developer
    already has it (False): `source` is who first added the skill and never changes (#28)."""
    existing = profile_skill_of(
        session, developer, skill_id=skill_id, custom_skill_id=custom_skill_id
    )
    profile_skill = existing or ProfileSkill(
        developer_id=developer.id or 0,
        skill_id=skill_id,
        custom_skill_id=custom_skill_id,
        source=source,
        **rating.model_dump(),
    )
    profile_skill.sqlmodel_update(rating.model_dump())
    session.add(profile_skill)
    session.commit()
    return existing is None


def find_profile_skill(session: Session, developer: Developer, row_id: int) -> ProfileSkill | None:
    """A row of this developer's profile; None for any other id, even one that exists."""
    profile_skill = session.get(ProfileSkill, row_id)
    if profile_skill is None or profile_skill.developer_id != developer.id:
        return None
    return profile_skill


def rate_skill(roadmaps: Roadmaps, profile_skill: ProfileSkill, rating: SkillRating) -> bool:
    """Change a profile skill's level and years, and re-plan the active roadmap. False, with
    nothing changed, when a concurrent request removed the skill first."""
    profile_skill.sqlmodel_update(rating.model_dump())
    roadmaps.session.add(profile_skill)
    try:
        roadmaps.session.commit()
    except StaleDataError:
        roadmaps.session.rollback()
        return False
    roadmaps.replan_active()
    return True


def remove_skill(roadmaps: Roadmaps, profile_skill: ProfileSkill) -> None:
    """Remove a skill from the profile, and re-plan the active roadmap."""
    roadmaps.session.delete(profile_skill)
    roadmaps.session.commit()
    roadmaps.replan_active()
