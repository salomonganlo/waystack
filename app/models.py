"""Persistence: SQLModel tables.

A schema change here needs a migration: `uv run alembic revision --autogenerate -m "..."`.
"""

from collections.abc import Iterable, Mapping, Sequence
from datetime import UTC, date, datetime
from decimal import ROUND_CEILING, Decimal
from enum import StrEnum
from typing import Any, Self
from uuid import UUID

from sqlalchemy import (
    JSON,
    BigInteger,
    CheckConstraint,
    Connection,
    Dialect,
    Enum,
    Index,
    TypeDecorator,
    UniqueConstraint,
    event,
    insert,
    text,
)
from sqlalchemy.orm import Mapper
from sqlmodel import Field, Relationship, SQLModel

from app.domain import gap
from app.domain.budget import CallStatus, Period
from app.domain.enrichment import (
    MAX_STEP_TEXT,
    MAX_SUMMARY,
    EnrichmentState,
    TextSource,
    WrittenText,
)
from app.domain.evidence import MAX_AI_USE, MAX_HINT, MAX_TEXT, Evidence, Review, Verdict
from app.domain.follow_ups import MAX_QUESTION_LENGTH, FollowUpAnswer
from app.domain.market import (
    CompanyPosts,
    MarketCheck,
    Post,
    SearchScope,
    decode_skill,
    encode_skill,
)
from app.domain.path import AI_TIPS, PlannedStep, StepStatus
from app.domain.product_needs import (
    Need,
    PrioritySource,
    Purpose,
    decode_need,
    encode_need,
    priority_source,
)
from app.domain.profile import (
    MAX_DISPLAY_NAME,
    GoalSource,
    GoalType,
    LearningFormat,
    Level,
    SkillSource,
)
from app.domain.replan import ChangeKind, ChangeReason, StepChange, VersionStep
from app.domain.resources import Resource
from app.domain.skill_graph import skill_name_key
from app.domain.target_companies import MAX_COMPANY_NAME, NamedCompany, company_key

DEFAULT_HOURS_PER_WEEK = 5


def stored_as_text(members: type[StrEnum]) -> Enum:
    """The column type of every enum here: its member name as text on both databases. A
    Postgres enum type would need its own `ALTER TYPE` migration for each new member (D48)."""
    return Enum(members, native_enum=False)


class NanoDollars(TypeDecorator[Decimal]):
    """An amount in US dollars, stored as a whole number of billionths: exact, sums included,
    on both databases (SQLite has no decimal type). A finer amount is rounded up."""

    impl = BigInteger
    cache_ok = True

    def process_bind_param(self, value: Decimal | None, dialect: Dialect) -> int | None:
        if value is None:
            return None
        return int(value.scaleb(9).to_integral_value(ROUND_CEILING))

    def process_result_value(self, value: Any | None, dialect: Dialect) -> Decimal | None:
        return None if value is None else Decimal(value).scaleb(-9)  # Postgres sums to a Decimal


class Developer(SQLModel, table=True):
    id: int | None = Field(default=None, primary_key=True)
    display_name: str = Field(max_length=MAX_DISPLAY_NAME)
    # Of a developer made in the profile picker (local mode); on the hosted site it is `Account`'s.
    email: str | None = Field(default=None, unique=True, index=True)
    # The model to ask first, as `provider:model`: only the name, never a key.
    preferred_model: str | None = None
    # The date the developer needs income from their path by; only ever date math (D28).
    runway_end: date | None = None
    # The day the runway was set or last confirmed; set exactly when `runway_end` is (#131).
    runway_set_on: date | None = None


class EmailRefusal(StrEnum):
    """Why the hosted site opens nothing but "Your account" for someone who has an account."""

    NOT_VERIFIED = "not verified"
    TEMPORARY = "temporary"


class Account(SQLModel, table=True):
    """How a developer signs in on the hosted site (#260): one for each developer, found by
    `issuer` and `subject` only, never by the email."""

    __table_args__ = (UniqueConstraint("issuer", "subject", name="uq_account_issuer_subject"),)

    developer_id: int = Field(primary_key=True, foreign_key="developer.id", ondelete="CASCADE")
    issuer: str
    subject: str  # the person's ID at the issuer
    email: str  # as of the last sign-in; two accounts may have the same one
    # Of that email: its AI use counts for whoever has the address (`app/kept_usage.py`).
    email_fingerprint: str | None = Field(default=None, index=True, repr=False)
    email_verified_at: datetime  # when a sign-in first brought this email as verified
    created_at: datetime
    last_sign_in_at: datetime
    last_active_at: datetime  # at most a day behind, assistants included
    # GitHub imports in the hour that began at `github_imports_since` (`app/github_import.py`).
    github_imports: int = Field(default=0, sa_column_kwargs={"server_default": "0"})
    github_imports_since: datetime | None = None
    # As of the last sign-in; assistants get nothing while it is set. A browser has its session's.
    email_refusal: EmailRefusal | None = Field(default=None, sa_type=stored_as_text(EmailRefusal))


class WebSession(SQLModel, table=True):
    """One signed-in browser of the hosted site (ADR 0006). The browser's cookie has the random
    value; only its SHA-256 is here, so that a copy of the database opens no session."""

    __tablename__ = "web_session"  # pyright: ignore[reportAssignmentType]

    token_hash: str = Field(primary_key=True, max_length=64)
    developer_id: int = Field(foreign_key="developer.id", ondelete="CASCADE", index=True)
    created_at: datetime
    last_used_at: datetime  # at most a day behind
    expires_at: datetime = Field(index=True)  # however much it is used
    # When the person last proved at the sign-in service who they are; None when it signed them in
    # without asking, or did not say. Deleting the account needs a recent one.
    proved_at: datetime | None = None
    # Set when a new account would be refused with their email of now: the session then only
    # opens "Your account", to download the data or delete it.
    email_refusal: EmailRefusal | None = Field(default=None, sa_type=stored_as_text(EmailRefusal))


class AssistantApproval(SQLModel, table=True):
    """One time a developer let an assistant use their data (#303, ADR 0007), from its first call
    on. A connected assistant is all approvals of one client that are not removed. A removed one
    stays, because the sign-in service may still give its assistant new tokens."""

    __tablename__ = "assistant_approval"  # pyright: ignore[reportAssignmentType]
    __table_args__ = (
        UniqueConstraint(
            "developer_id", "grant_id", name="uq_assistant_approval_developer_id_grant_id"
        ),
    )

    id: int | None = Field(default=None, primary_key=True)
    developer_id: int = Field(foreign_key="developer.id", ondelete="CASCADE")
    client_id: str  # the assistant's ID at the sign-in service: the address of its description
    grant_id: str  # the approval's ID there, the same in every token that comes from it
    first_used_at: datetime
    last_used_at: datetime  # at most an hour behind
    removed_at: datetime | None = None


class AccountDeletion(SQLModel, table=True):
    """The deletion record of an account of the hosted site (#262): Waystack's data is gone, and
    the sign-in service deletes the person too, now or at a later try. It holds no email, and
    refuses every sign-in of that subject. Removed once every backup is older."""

    __tablename__ = "account_deletion"  # pyright: ignore[reportAssignmentType]

    issuer: str = Field(primary_key=True)
    subject: str = Field(primary_key=True)
    requested_at: datetime  # Waystack's data went in the same transaction
    sign_in_removed_at: datetime | None = None  # when the sign-in service had them no more
    attempts: int = 0
    next_attempt_at: datetime
    last_error: str | None = None  # its class only


class CustomSkill(SQLModel, table=True):
    """A skill that is not in the skill graph (e.g. Rust), of the one developer who added it:
    nobody else sees it (#260). It has no parent."""

    __tablename__ = "custom_skills"  # pyright: ignore[reportAssignmentType]
    __table_args__ = (
        UniqueConstraint("developer_id", "name_key", name="uq_custom_skills_developer_id_name_key"),
    )

    id: int | None = Field(default=None, primary_key=True)
    developer_id: int = Field(foreign_key="developer.id", ondelete="CASCADE")
    name: str
    name_key: str  # skill_name_key(name): one row per key and developer


@event.listens_for(Developer, "after_insert")
def _add_baseline_skill(
    _mapper: Mapper[Developer], connection: Connection, developer: Developer
) -> None:
    """Every developer has the baseline skill from the start, however they are made (D59)."""
    name = gap.BASELINE_SKILL_NAME
    connection.execute(
        insert(CustomSkill).values(
            developer_id=developer.id, name=name, name_key=skill_name_key(name)
        )
    )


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
    # Only their own: a damaged SQLite file can hold the ID of somebody else's.
    custom_skill: CustomSkill | None = Relationship(
        sa_relationship_kwargs={
            "primaryjoin": "and_(ProfileSkill.custom_skill_id == CustomSkill.id,"
            " ProfileSkill.developer_id == CustomSkill.developer_id)",
            "viewonly": True,
        }
    )
    level: Level = Field(sa_type=stored_as_text(Level))
    years: int
    source: SkillSource = Field(default=SkillSource.MANUAL, sa_type=stored_as_text(SkillSource))

    @property
    def skill(self) -> gap.SkillKey:
        if self.skill_id is not None:
            return self.skill_id
        assert self.custom_skill_id is not None  # a graph skill or a custom skill
        return gap.CustomSkillRef(self.custom_skill_id)


class DomainExperience(SQLModel, table=True):
    """A domain a developer has worked in, with whole years; shared by all their roadmaps."""

    __tablename__ = "domain_experience"  # pyright: ignore[reportAssignmentType]
    __table_args__ = (UniqueConstraint("developer_id", "domain_key"),)

    id: int | None = Field(default=None, primary_key=True)
    developer_id: int = Field(foreign_key="developer.id", index=True)
    domain: str
    domain_key: str  # domain_key(domain): one row per key and developer
    years: int


class Roadmap(SQLModel, table=True):
    """One goal of a developer, with its target skills; at most one roadmap is active, and
    at most one is made from each goal template."""

    __table_args__ = (
        Index(
            "uq_roadmap_one_active_per_developer",
            "developer_id",
            unique=True,
            sqlite_where=text("is_active"),
            postgresql_where=text("is_active"),
        ),
        Index(
            "uq_roadmap_one_per_goal_template",
            "developer_id",
            "template_id",
            unique=True,
            sqlite_where=text("goal_source = 'TEMPLATE'"),
            postgresql_where=text("goal_source = 'TEMPLATE'"),
        ),
    )

    id: int | None = Field(default=None, primary_key=True)
    developer_id: int = Field(foreign_key="developer.id", index=True)
    goal_type: GoalType = Field(sa_type=stored_as_text(GoalType))
    goal_text: str
    template_id: str | None = None  # the goal template it was made from, if any
    goal_source: GoalSource = Field(default=GoalSource.TEMPLATE, sa_type=stored_as_text(GoalSource))
    # Why the AI could not interpret the goal, in words fit for the developer; never
    # raw provider text.
    ai_unavailable_reason: str | None = None
    hours_per_week: int = DEFAULT_HOURS_PER_WEEK
    target_date: date | None = None
    # Weeks kept free before the runway's end; None means the default of the goal type.
    buffer_weeks: int | None = None
    # The one domain this roadmap aims at (a fixed-list entry or free text), if any.
    target_domain: str | None = None
    # Fewest kept job posts for the market to order the path (10 to 50); None means 20.
    market_min_posts: int | None = None
    # A new-stack goal's "for a job, or to build something?" answer; None: not asked (role,
    # project) or not answered (a job).
    purpose: Purpose | None = Field(default=None, sa_type=stored_as_text(Purpose))
    # What a building roadmap's product needs are asked about; None means the goal text.
    project_description: str | None = None
    # Stored for the AI layer, which picks resources in this format; the fixed fallback
    # resources (doc links) are the same for every format.
    preferred_format: LearningFormat = Field(
        default=LearningFormat.HANDS_ON, sa_type=stored_as_text(LearningFormat)
    )
    is_active: bool = True
    targets: list["RoadmapTarget"] = Relationship(
        back_populates="roadmap", sa_relationship_kwargs={"order_by": "RoadmapTarget.id"}
    )
    follow_ups: list["RoadmapFollowUp"] = Relationship(
        back_populates="roadmap", sa_relationship_kwargs={"order_by": "RoadmapFollowUp.position"}
    )

    @property
    def priority_source(self) -> PrioritySource:
        return priority_source(self.goal_type, self.purpose)

    @property
    def description(self) -> str:
        """The project a building roadmap's product needs are asked about."""
        return self.project_description or self.goal_text


class ProductNeeds(SQLModel, table=True):
    """What the last product needs ranking of a building roadmap found: the skills its first
    working version cannot ship without, most needed first, and the project description it
    was asked about. One per roadmap; a refresh replaces it and every re-plan reads it
    instead of asking again (#112)."""

    __tablename__ = "product_needs"  # pyright: ignore[reportAssignmentType]

    id: int | None = Field(default=None, primary_key=True)
    roadmap_id: int = Field(foreign_key="roadmap.id", unique=True)
    taken_on: date
    description: str  # the roadmap's project description when ranked
    # [{"skill": token} for a known skill, or {"name": ...} for a new one], most needed first
    needs: list[dict[str, str]] = Field(sa_type=JSON)

    @classmethod
    def storing(
        cls, roadmap_id: int, taken_on: date, description: str, needs: Iterable[Need]
    ) -> Self:
        return cls(
            roadmap_id=roadmap_id,
            taken_on=taken_on,
            description=description,
            needs=[encode_need(need) for need in needs],
        )

    def ranked(self) -> list[Need]:
        return [decode_need(stored) for stored in self.needs]


class TargetCompany(SQLModel, table=True):
    """A company the developer would like to work for, named on a roadmap (at most five).
    Its `domain`, if the developer gives one, can suggest the roadmap's target domain."""

    __tablename__ = "target_company"  # pyright: ignore[reportAssignmentType]
    __table_args__ = (UniqueConstraint("roadmap_id", "name_key"),)

    id: int | None = Field(default=None, primary_key=True)
    roadmap_id: int = Field(foreign_key="roadmap.id", index=True)
    name: str = Field(max_length=MAX_COMPANY_NAME)
    name_key: str  # company_key(name): one row per key and roadmap
    domain: str | None = None
    # The key of its job board, if the developer gave one (#170): matched in place of the name.
    board: str | None = Field(default=None, max_length=MAX_COMPANY_NAME)

    def named(self) -> NamedCompany:
        """The company as its search needs it."""
        return NamedCompany(self.name, self.board or self.name_key)


class MarketSnapshot(SQLModel, table=True):
    """What the last market check of a role roadmap found: the kept job posts with the skills
    each names, and the search that gave them. One per roadmap; a refresh replaces it and
    every re-plan reads it instead of searching again (D30)."""

    __tablename__ = "market_snapshot"  # pyright: ignore[reportAssignmentType]

    id: int | None = Field(default=None, primary_key=True)
    roadmap_id: int = Field(foreign_key="roadmap.id", unique=True)
    taken_on: date
    # The search the posts came from.
    scope: SearchScope = Field(sa_type=stored_as_text(SearchScope))
    domain: str | None = None  # the domain that search named, if any
    target_domain: str | None = None  # the target domain the check was asked about
    query: str
    widened: bool  # the first search of the plan gave too few posts
    # [{"company", "title", "site", "published" (ISO or null), "url", "skills" (required, or
    # keyword-counted: tokens), "nice" (tokens), "candidates" (required names no skill has),
    # "nice_candidates" (nice to have; missing in older rows: their candidates are required)}]
    posts: list[dict[str, Any]] = Field(sa_type=JSON)
    # The target companies' posts, apart from `posts` (#111): [{"company", "failed" (its
    # search failed), "posts" (as in `posts`)}]; None in a row taken before #111.
    company_posts: list[dict[str, Any]] | None = Field(default=None, sa_type=JSON)

    @classmethod
    def storing(
        cls, roadmap_id: int, taken_on: date, target_domain: str | None, check: MarketCheck
    ) -> Self:
        return cls(
            roadmap_id=roadmap_id,
            taken_on=taken_on,
            scope=check.step.scope,
            domain=check.step.domain,
            target_domain=target_domain,
            query=check.query,
            widened=check.widened,
            posts=[_post_row(post) for post in check.posts],
            company_posts=[
                {
                    "company": group.company,
                    "failed": group.failed,
                    "posts": [_post_row(post) for post in group.posts],
                }
                for group in check.companies
            ],
        )

    def kept_posts(self) -> list[Post]:
        return [_post_from_row(row) for row in self.posts]

    def searched_company_groups(self, companies: Iterable["TargetCompany"]) -> list[CompanyPosts]:
        """The posts of the target `companies` named now, as searched with this snapshot (a
        failed search has none); a company named since is not among them (none before #111)."""
        named = {company.name_key for company in companies}
        return [group for group in self.company_groups() if company_key(group.company) in named]

    def company_groups(self) -> list[CompanyPosts]:
        """The posts of every company that was searched with this snapshot."""
        return [
            CompanyPosts(
                group["company"],
                tuple(_post_from_row(row) for row in group["posts"]),
                group["failed"],
            )
            for group in self.company_posts or ()
        ]


def _post_row(post: Post) -> dict[str, Any]:
    """A kept post as a snapshot stores it: its text and page are never stored."""
    return {
        "company": post.company,
        "title": post.title,
        "site": post.site,
        "published": post.published.isoformat() if post.published else None,
        "url": post.url,
        "skills": sorted(encode_skill(skill) for skill in post.skills),
        "nice": sorted(encode_skill(skill) for skill in post.nice),
        "candidates": list(post.candidates),
        "nice_candidates": list(post.nice_candidates),
    }


def _post_from_row(row: Mapping[str, Any]) -> Post:
    return Post(
        company=row["company"],
        title=row["title"],
        site=row["site"],
        published=date.fromisoformat(row["published"]) if row["published"] else None,
        url=row["url"],
        skills=frozenset(decode_skill(token) for token in row["skills"]),
        nice=frozenset(decode_skill(token) for token in row.get("nice", ())),
        candidates=tuple(row.get("candidates", ())),
        nice_candidates=tuple(row.get("nice_candidates", ())),
    )


class RoadmapFollowUp(SQLModel, table=True):
    """An answered follow-up question of a roadmap's goal; skipped ones are not stored."""

    __tablename__ = "roadmap_follow_up"  # pyright: ignore[reportAssignmentType]
    __table_args__ = (UniqueConstraint("roadmap_id", "position"),)

    id: int | None = Field(default=None, primary_key=True)
    roadmap_id: int | None = Field(
        default=None, foreign_key="roadmap.id", index=True, nullable=False
    )
    roadmap: Roadmap | None = Relationship(back_populates="follow_ups")
    position: int  # 1 for the first answered question
    question: str = Field(max_length=MAX_QUESTION_LENGTH)
    answer: str = Field(max_length=MAX_QUESTION_LENGTH)

    @classmethod
    def storing(cls, answers: Iterable[FollowUpAnswer]) -> list[Self]:
        return [
            cls(position=position, question=a.question, answer=a.answer)
            for position, a in enumerate(answers, start=1)
        ]


class RoadmapTarget(SQLModel, table=True):
    """A target skill of a roadmap's goal: kept with the roadmap, so later edits to the
    goal templates do not change an existing roadmap behind the developer's back."""

    __table_args__ = (
        UniqueConstraint("roadmap_id", "skill_id"),
        UniqueConstraint("roadmap_id", "custom_skill_id"),
        CheckConstraint(
            "(skill_id IS NULL) != (custom_skill_id IS NULL)", name="ck_roadmaptarget_one_skill"
        ),
    )

    id: int | None = Field(default=None, primary_key=True)
    roadmap_id: int | None = Field(
        default=None, foreign_key="roadmap.id", index=True, nullable=False
    )
    roadmap: Roadmap | None = Relationship(back_populates="targets")
    skill_id: int | None = None  # id in the skill graph
    custom_skill_id: int | None = Field(default=None, foreign_key="custom_skills.id")
    level: Level = Field(sa_type=stored_as_text(Level))
    priority: int

    @property
    def skill(self) -> gap.SkillKey:
        if self.skill_id is not None:
            return self.skill_id
        assert self.custom_skill_id is not None  # a graph skill or a custom skill
        return gap.CustomSkillRef(self.custom_skill_id)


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
    kind: gap.AdjustmentKind = Field(sa_type=stored_as_text(gap.AdjustmentKind))
    skill_id: int | None = None  # id in the skill graph
    custom_skill_id: int | None = Field(default=None, foreign_key="custom_skills.id")
    level: Level | None = Field(default=None, sa_type=stored_as_text(Level))  # set for an add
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


class PathVersion(SQLModel, table=True):
    """One ordered list of steps for a roadmap; a re-plan makes the next number."""

    __tablename__ = "path_version"  # pyright: ignore[reportAssignmentType]
    __table_args__ = (UniqueConstraint("roadmap_id", "number"),)

    id: int | None = Field(default=None, primary_key=True)
    roadmap_id: int = Field(foreign_key="roadmap.id", index=True)
    number: int
    created_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
    # Enrichment attempts started that could reach a paid service, each counted before its
    # calls (D47).
    enrichment_attempts: int = Field(default=0, sa_column_kwargs={"server_default": "0"})
    # Until when the last attempt's request holds the version; None once it ended.
    enrichment_claimed_until: datetime | None = None
    summary: str | None = Field(default=None, max_length=MAX_SUMMARY)  # the AI's "what changed"
    summary_source: TextSource = Field(
        default=TextSource.PENDING,
        sa_type=stored_as_text(TextSource),
        sa_column_kwargs={"server_default": "PENDING"},
    )
    # Why a part of the last enrichment fell back, in words fit for the developer.
    ai_unavailable_reason: str | None = None
    steps: list["Step"] = Relationship(
        back_populates="path_version",
        sa_relationship_kwargs={"order_by": "Step.position", "cascade": "all, delete-orphan"},
    )
    # The path diff from the version before; empty for version 1.
    changes: list["PathChange"] = Relationship(
        back_populates="path_version",
        sa_relationship_kwargs={
            "order_by": "PathChange.position",
            "cascade": "all, delete-orphan",
        },
    )

    @property
    def needs_enrichment(self) -> bool:
        """A part of the AI enrichment is still to do: a step's text or resources, or the
        summary of a re-plan. A part that fell back for good is done."""
        return any(
            TextSource.PENDING in (s.text_source, s.resources_source) for s in self.steps
        ) or (bool(self.changes) and self.summary_source is TextSource.PENDING)

    @property
    def enrichment_tried(self) -> bool:
        """An attempt was made: counted, or not (no key is set) but with its failure kept."""
        return self.enrichment_attempts > 0 or self.ai_unavailable_reason is not None

    def enrichment_state(self, now: datetime, max_attempts: int) -> EnrichmentState:
        """Where the enrichment stands at `now`."""
        if not self.needs_enrichment:
            return EnrichmentState.DONE
        if self.enrichment_claimed_until is not None and self.enrichment_claimed_until > now:
            return EnrichmentState.RUNNING
        if self.enrichment_attempts >= max_attempts:
            return EnrichmentState.USED_UP
        return EnrichmentState.OPEN


class Step(SQLModel, table=True):
    """The work that closes one gap item, at its position in a path version."""

    __table_args__ = (
        UniqueConstraint("path_version_id", "position"),
        CheckConstraint(
            "(skill_id IS NULL) != (custom_skill_id IS NULL)", name="ck_step_one_skill"
        ),
    )

    id: int | None = Field(default=None, primary_key=True)
    path_version_id: int | None = Field(
        default=None, foreign_key="path_version.id", index=True, nullable=False
    )
    path_version: PathVersion | None = Relationship(back_populates="steps")
    position: int  # 1 for the first step
    skill_id: int | None = None  # id in the skill graph
    custom_skill_id: int | None = Field(default=None, foreign_key="custom_skills.id")
    current_level: Level | None = Field(sa_type=stored_as_text(Level))
    target_level: Level = Field(sa_type=stored_as_text(Level))
    objective: str
    checkpoint: str
    why_now: str
    resources: list[dict[str, str]] = Field(sa_type=JSON)  # [{"title": ..., "url": ...}]
    estimate_hours: int
    estimate_weeks: int
    status: StepStatus = Field(default=StepStatus.PENDING, sa_type=stored_as_text(StepStatus))
    ai_tip: str | None = Field(default=None, max_length=MAX_STEP_TEXT)  # the AI's pairing tip
    # Where the objective, checkpoint and why-now came from, and where the resources did.
    text_source: TextSource = Field(
        default=TextSource.PENDING,
        sa_type=stored_as_text(TextSource),
        sa_column_kwargs={"server_default": "PENDING"},
    )
    resources_source: TextSource = Field(
        default=TextSource.PENDING,
        sa_type=stored_as_text(TextSource),
        sa_column_kwargs={"server_default": "PENDING"},
    )

    @classmethod
    def planned(cls, step: PlannedStep, status: StepStatus = StepStatus.PENDING) -> Self:
        """The row that stores a planned step, pending unless told otherwise."""
        match step.skill:
            case gap.CustomSkillRef(id=custom_skill_id):
                skill_id = None
            case skill_id:
                custom_skill_id = None
        return cls(
            position=step.position,
            skill_id=skill_id,
            custom_skill_id=custom_skill_id,
            current_level=step.current_level,
            target_level=step.target_level,
            objective=step.objective,
            checkpoint=step.checkpoint,
            why_now=step.why_now,
            resources=[{"title": r.title, "url": r.url} for r in step.resources],
            estimate_hours=step.hours,
            estimate_weeks=step.weeks,
            status=status,
        )

    @property
    def work(self) -> tuple[gap.SkillKey, Level | None, Level]:
        """What the step closes. Steps of two path versions with the same work are the same."""
        return self.skill, self.current_level, self.target_level

    def carry_enrichment(self, previous: "Step", *, only_from_ai: bool = False) -> None:
        """Keep what the enrichment made of the same step (same skill and levels) in the
        version before: its AI text and found resources, or (unless `only_from_ai`) a fallback
        kept for good, so a re-plan asks nothing twice. A part this step has already is kept,
        one still pending there stays pending, and template text and links stay as planned
        now."""
        kept = {TextSource.AI} if only_from_ai else {TextSource.AI, TextSource.FALLBACK}
        if self.text_source is TextSource.PENDING and previous.text_source in kept:
            self.text_source = previous.text_source
            if previous.text_source is TextSource.AI:
                self.objective, self.checkpoint = previous.objective, previous.checkpoint
                self.why_now = previous.why_now
                self.ai_tip = previous.ai_tip
        if self.resources_source is TextSource.PENDING and previous.resources_source in kept:
            self.resources_source = previous.resources_source
            if previous.resources_source is TextSource.AI:
                self.resources = list(previous.resources)

    def store_text(self, text: WrittenText | None) -> None:
        """The AI's text for this step, or (None) its template text, kept for good."""
        if text is None:
            self.text_source = TextSource.FALLBACK
            return
        self.objective, self.checkpoint, self.why_now = (
            text.objective,
            text.checkpoint,
            text.why_now,
        )
        self.ai_tip = text.ai_tip
        self.text_source = TextSource.AI

    def store_resources(self, resources: Sequence[Resource] | None) -> None:
        """The resources search found, or (None) the fallback doc links, kept for good."""
        if resources is None:
            self.resources_source = TextSource.FALLBACK
            return
        self.resources = [{"title": r.title, "url": r.url} for r in resources]
        self.resources_source = TextSource.AI

    def as_planned(self) -> PlannedStep:
        """The planned step this row stores."""
        return PlannedStep(
            skill=self.skill,
            position=self.position,
            current_level=self.current_level,
            target_level=self.target_level,
            objective=self.objective,
            checkpoint=self.checkpoint,
            why_now=self.why_now,
            resources=tuple(Resource(**resource) for resource in self.resources),
            hours=self.estimate_hours,
            weeks=self.estimate_weeks,
        )

    @property
    def pairing_tip(self) -> str:
        """The AI's tip for learning this step with an AI assistant, or the fixed tip for
        its target level."""
        return self.ai_tip or AI_TIPS[self.target_level]

    @property
    def skill(self) -> gap.SkillKey:
        if self.skill_id is not None:
            return self.skill_id
        assert self.custom_skill_id is not None  # a graph skill or a custom skill
        return gap.CustomSkillRef(self.custom_skill_id)

    def as_version_step(self) -> VersionStep:
        return VersionStep(self.as_planned(), self.status)

    @property
    def is_done(self) -> bool:
        return self.status is not StepStatus.PENDING

    @property
    def is_self_reported(self) -> bool:
        return self.status is StepStatus.DONE_SELF_REPORTED


class PathChange(SQLModel, table=True):
    """One line of a path version's path diff: a step's skill kept, added or dropped, and
    why. `implied_for` is the child skill of a new implied skill."""

    __tablename__ = "path_change"  # pyright: ignore[reportAssignmentType]
    __table_args__ = (
        UniqueConstraint("path_version_id", "position"),
        CheckConstraint(
            "(skill_id IS NULL) != (custom_skill_id IS NULL)", name="ck_path_change_one_skill"
        ),
    )

    id: int | None = Field(default=None, primary_key=True)
    path_version_id: int | None = Field(
        default=None, foreign_key="path_version.id", index=True, nullable=False
    )
    path_version: PathVersion | None = Relationship(back_populates="changes")
    position: int  # 1 for the first line of the diff
    skill_id: int | None = None  # id in the skill graph
    custom_skill_id: int | None = Field(default=None, foreign_key="custom_skills.id")
    target_level: Level = Field(sa_type=stored_as_text(Level))
    kind: ChangeKind = Field(sa_type=stored_as_text(ChangeKind))
    reason: ChangeReason = Field(sa_type=stored_as_text(ChangeReason))
    implied_for: int | None = None  # id in the skill graph
    # For a market change: the skill's share of posts before and after a refresh, in percent.
    before_percent: int | None = None
    after_percent: int | None = None
    # For a product needs change: the skill's rank before and after a refresh (None: unranked).
    before_rank: int | None = None
    after_rank: int | None = None

    @classmethod
    def storing(cls, position: int, change: StepChange) -> Self:
        """The row that stores `change` as line `position` of the diff."""
        match change.skill:
            case gap.CustomSkillRef(id=custom_skill_id):
                skill_id = None
            case skill_id:
                custom_skill_id = None
        row = cls(
            position=position,
            skill_id=skill_id,
            custom_skill_id=custom_skill_id,
            target_level=change.target_level,
            kind=change.kind,
            reason=change.reason,
            implied_for=change.implied_for,
        )
        if (shift := change.shift) is not None:  # a market share, or a product needs rank
            if change.reason is ChangeReason.MARKET:
                row.before_percent, row.after_percent = shift.before, shift.after
            else:
                row.before_rank, row.after_rank = shift.before, shift.after
        return row

    @property
    def skill(self) -> gap.SkillKey:
        if self.skill_id is not None:
            return self.skill_id
        assert self.custom_skill_id is not None  # a graph skill or a custom skill
        return gap.CustomSkillRef(self.custom_skill_id)


class EvidenceSubmission(SQLModel, table=True):
    """Evidence submitted for a step's checkpoint, with its review. Every attempt is kept;
    without the AI there is no verdict, and the step can be self-reported instead.

    Kept by roadmap and skill, not by step row: a re-plan stores new step rows, and the
    attempts must stay listed under the step for the same skill.
    """

    __tablename__ = "evidence_submission"  # pyright: ignore[reportAssignmentType]
    __table_args__ = (
        CheckConstraint(
            "(skill_id IS NULL) != (custom_skill_id IS NULL)",
            name="ck_evidence_submission_one_skill",
        ),
    )

    id: int | None = Field(default=None, primary_key=True)
    roadmap_id: int = Field(foreign_key="roadmap.id", index=True)
    skill_id: int | None = None  # id in the skill graph
    custom_skill_id: int | None = Field(default=None, foreign_key="custom_skills.id")
    text: str = Field(max_length=MAX_TEXT)
    link: str | None = None
    link_read: bool | None = None  # None without a link
    ai_use: str | None = Field(default=None, max_length=MAX_AI_USE)  # how they used AI
    # None when the AI was unavailable.
    verdict: Verdict | None = Field(default=None, sa_type=stored_as_text(Verdict))
    hint: str | None = Field(default=None, max_length=MAX_HINT)
    ai_available: bool
    created_at: datetime = Field(default_factory=lambda: datetime.now(UTC))

    @classmethod
    def storing(
        cls,
        roadmap_id: int,
        step: Step,
        evidence: Evidence,
        review: Review | None,
        *,
        link_read: bool | None,
    ) -> Self:
        """The row that stores one attempt at the step's checkpoint and its review (None
        when the AI was unavailable)."""
        return cls(
            roadmap_id=roadmap_id,
            skill_id=step.skill_id,
            custom_skill_id=step.custom_skill_id,
            text=evidence.text,
            link=evidence.link,
            ai_use=evidence.ai_use,
            link_read=link_read,
            verdict=review.verdict if review else None,
            hint=review.hint if review else None,
            ai_available=review is not None,
        )

    @property
    def skill(self) -> gap.SkillKey:
        if self.skill_id is not None:
            return self.skill_id
        assert self.custom_skill_id is not None  # a graph skill or a custom skill
        return gap.CustomSkillRef(self.custom_skill_id)


class CheckKind(StrEnum):
    """Stored by member name: on Postgres, one longer than `PRODUCT_NEEDS` needs a migration."""

    MARKET = "market"
    PRODUCT_NEEDS = "product needs"
    REVIEW = "evidence review"


class RunningCheck(SQLModel, table=True):
    """The last market check, product needs ranking or evidence review of a roadmap: who makes
    it, so that two requests never pay for the same one at once (`app.running_checks`)."""

    __tablename__ = "running_check"  # pyright: ignore[reportAssignmentType]

    roadmap_id: int = Field(foreign_key="roadmap.id", primary_key=True)
    kind: CheckKind = Field(primary_key=True, sa_type=stored_as_text(CheckKind))
    question: str  # a digest of what is asked
    claim_id: UUID  # the request that makes it
    claimed_until: datetime  # in the past once it ended
    answered_at: datetime | None = None  # None while it runs, or when it failed
    # What a part of the answer fell back for, in the words of the AI unavailable notice.
    ai_unavailable_reason: str | None = None


class LedgerEntry(SQLModel, table=True):
    """One attempt at a paid AI or search call (ADR 0005), written before it is made. Numbers
    and names only: never a prompt, an answer, a search query or a link."""

    __tablename__ = "paid_call"  # pyright: ignore[reportAssignmentType]
    __table_args__ = (
        Index("ix_paid_call_developer_id_reserved_at", "developer_id", "reserved_at"),
        Index(
            "ix_paid_call_open",
            "reserved_at",
            sqlite_where=text("status = 'RESERVED'"),
            postgresql_where=text("status = 'RESERVED'"),
        ),
        Index(
            "ix_paid_call_email_fingerprint",
            "email_fingerprint",
            sqlite_where=text("email_fingerprint IS NOT NULL"),
            postgresql_where=text("email_fingerprint IS NOT NULL"),
        ),
    )

    id: UUID = Field(primary_key=True)
    # None for a call that no developer asked for, and once their data is deleted.
    developer_id: int | None = Field(default=None, foreign_key="developer.id", ondelete="SET NULL")
    # Of the email it was made with, once the account has another one or is deleted, until the
    # month ends (`app/kept_usage.py`). Personal data.
    email_fingerprint: str | None = Field(default=None, repr=False)
    request_id: UUID | None = None  # the developer's request that made it, with other calls
    kind: str  # the graph node, or which Tavily call
    provider: str
    model: str
    status: CallStatus = Field(default=CallStatus.RESERVED, sa_type=stored_as_text(CallStatus))
    # US dollars: the most the call can cost, and what it did cost. None when the price is not
    # known, and `cost` until the call is settled.
    reserved: Decimal | None = Field(
        sa_type=NanoDollars, sa_column_kwargs={"name": "reserved_nano_usd"}
    )
    cost: Decimal | None = Field(
        default=None, sa_type=NanoDollars, sa_column_kwargs={"name": "cost_nano_usd"}
    )
    reserved_at: datetime = Field(index=True)  # its day, month and year pay for the call
    settled_at: datetime | None = None


class BudgetWarning(SQLModel, table=True):
    """A warning the owner got about the site budget: the key lets only one process give it, and
    once in each period for each amount of the limit (`app.budget_warnings`). It says
    nothing about any developer."""

    __tablename__ = "budget_warning"  # pyright: ignore[reportAssignmentType]

    period: Period = Field(primary_key=True, sa_type=stored_as_text(Period))
    since: date = Field(primary_key=True)  # the first day of the period, UTC
    most: Decimal = Field(  # the limit, in US dollars: a changed one warns afresh
        primary_key=True, sa_type=NanoDollars, sa_column_kwargs={"name": "most_nano_usd"}
    )
    percent: int = Field(primary_key=True, sa_column_kwargs={"autoincrement": False})
    warned_at: datetime
