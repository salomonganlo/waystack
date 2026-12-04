"""Persistence: SQLModel tables.

A schema change here needs a migration: `uv run alembic revision --autogenerate -m "..."`.
"""

from sqlalchemy import Index, UniqueConstraint, text
from sqlmodel import Field, Relationship, SQLModel

from app.domain.profile import GoalType, Level, SkillSource


class Developer(SQLModel, table=True):
    id: int | None = Field(default=None, primary_key=True)
    display_name: str
    email: str = Field(unique=True, index=True)


class CustomSkill(SQLModel, table=True):
    """A skill that is not in the skill graph (e.g. Rust). It has no parent."""

    __tablename__ = "custom_skills"  # pyright: ignore[reportAssignmentType]

    id: int | None = Field(default=None, primary_key=True)
    name: str = Field(unique=True, index=True)
    name_key: str = Field(unique=True, index=True)  # skill_name_key(name): one row per key


class ProfileSkill(SQLModel, table=True):
    """One skill of a developer's skill profile: a graph skill or a custom skill."""

    __table_args__ = (
        UniqueConstraint("developer_id", "skill_id"),
        UniqueConstraint("developer_id", "custom_skill_id"),
    )

    id: int | None = Field(default=None, primary_key=True)
    developer_id: int = Field(foreign_key="developer.id", index=True)
    skill_id: int | None = None  # id in the skill graph
    custom_skill_id: int | None = Field(default=None, foreign_key="custom_skills.id")
    custom_skill: CustomSkill | None = Relationship()
    level: Level
    years: float
    source: SkillSource = SkillSource.MANUAL


class Roadmap(SQLModel, table=True):
    """One goal of a developer, with its target skills; at most one roadmap is active."""

    __table_args__ = (
        Index(
            "uq_roadmap_one_active_per_developer",
            "developer_id",
            unique=True,
            sqlite_where=text("is_active"),
        ),
    )

    id: int | None = Field(default=None, primary_key=True)
    developer_id: int = Field(foreign_key="developer.id", index=True)
    goal_type: GoalType
    goal_text: str
    template_id: str | None = None  # the goal template it was made from, if any
    is_active: bool = True
    targets: list["RoadmapTarget"] = Relationship(back_populates="roadmap")


class RoadmapTarget(SQLModel, table=True):
    """A target skill of a roadmap's goal: kept with the roadmap, so later edits to the
    goal templates do not change an existing roadmap behind the developer's back."""

    __table_args__ = (UniqueConstraint("roadmap_id", "skill_id"),)

    id: int | None = Field(default=None, primary_key=True)
    roadmap_id: int | None = Field(
        default=None, foreign_key="roadmap.id", index=True, nullable=False
    )
    roadmap: Roadmap | None = Relationship(back_populates="targets")
    skill_id: int  # id in the skill graph
    level: Level
    priority: int
