"""Persistence: SQLModel tables.

A schema change here needs a migration: `uv run alembic revision --autogenerate -m "..."`.
"""

from datetime import UTC, date, datetime
from typing import Self

from sqlalchemy import CheckConstraint, Index, UniqueConstraint, text
from sqlmodel import Field, Relationship, SQLModel

from app.domain import gap
from app.domain.profile import GoalType, LearningFormat, Level, SkillSource

DEFAULT_HOURS_PER_WEEK = 5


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
    hours_per_week: int = DEFAULT_HOURS_PER_WEEK
    target_date: date | None = None
    preferred_format: LearningFormat = LearningFormat.HANDS_ON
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


class GapAdjustment(SQLModel, table=True):
    """A developer's own change to a roadmap's gap: a graph or custom skill added with a
    target level, or excluded. Reapplied in creation order on every re-plan."""

    __table_args__ = (
        CheckConstraint(
            "(skill_id IS NULL) != (custom_skill_id IS NULL)", name="ck_gapadjustment_one_skill"
        ),
        CheckConstraint(
            "(kind = 'ADD') = (level IS NOT NULL)", name="ck_gapadjustment_level_when_adding"
        ),
    )

    id: int | None = Field(default=None, primary_key=True)
    roadmap_id: int = Field(foreign_key="roadmap.id", index=True)
    kind: gap.AdjustmentKind
    skill_id: int | None = None  # id in the skill graph
    custom_skill_id: int | None = Field(default=None, foreign_key="custom_skills.id")
    level: Level | None = None  # set for an add
    created_at: datetime = Field(default_factory=lambda: datetime.now(UTC))

    @classmethod
    def storing(cls, roadmap_id: int, adjustment: gap.GapAdjustment) -> Self:
        """The row that stores `adjustment` for the roadmap."""
        match adjustment.skill:
            case gap.CustomSkillRef(id=custom_skill_id):
                skill_id = None
            case skill_id:
                custom_skill_id = None
        return cls(
            roadmap_id=roadmap_id,
            kind=adjustment.kind,
            skill_id=skill_id,
            custom_skill_id=custom_skill_id,
            level=adjustment.level,
        )

    @property
    def skill(self) -> gap.SkillKey:
        if self.skill_id is not None:
            return self.skill_id
        assert self.custom_skill_id is not None  # a graph skill or a custom skill
        return gap.CustomSkillRef(self.custom_skill_id)

    def as_adjustment(self) -> gap.GapAdjustment:
        return gap.GapAdjustment(self.kind, self.skill, self.level)
