"""Persistence: SQLModel tables."""

from sqlalchemy import UniqueConstraint
from sqlmodel import Field, Relationship, SQLModel

from app.domain.profile import Level, SkillSource


class Developer(SQLModel, table=True):
    id: int | None = Field(default=None, primary_key=True)
    display_name: str
    email: str = Field(unique=True, index=True)


class CustomSkill(SQLModel, table=True):
    """A skill that is not in the skill graph (e.g. Rust). It has no parent."""

    __tablename__ = "custom_skills"  # pyright: ignore[reportAssignmentType]

    id: int | None = Field(default=None, primary_key=True)
    name: str = Field(unique=True, index=True)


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


# Every table above is registered here; the engine creates them all on startup.
metadata = SQLModel.metadata
