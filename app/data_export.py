"""Everything Waystack holds of one developer, as one JSON document they can keep (#262).

    export = export_data(session, graph, developer, now=now)
    export_filename(now)

Built when asked for and never stored. The models say what is in it: a new column is only
exported once someone adds it here, and `tests/unit/test_data_export.py` fails for a new table
until it is exported or left out for a reason.
"""

from collections.abc import Iterable
from datetime import date, datetime
from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, Field
from sqlmodel import Session, col, select

from app.assistants import assistant_name
from app.domain.enrichment import TextSource
from app.domain.evidence import Verdict
from app.domain.gap import AdjustmentKind, CustomSkillRef, SkillKey
from app.domain.market import NewSkill, Post, SearchScope
from app.domain.path import StepStatus
from app.domain.product_needs import Purpose
from app.domain.profile import GoalSource, GoalType, LearningFormat, Level, SkillSource
from app.domain.replan import ChangeKind, ChangeReason
from app.domain.skill_graph import SkillGraph
from app.models import (
    Account,
    AssistantApproval,
    CustomSkill,
    Developer,
    DomainExperience,
    EvidenceSubmission,
    GapAdjustment,
    LedgerEntry,
    MarketSnapshot,
    PathChange,
    PathVersion,
    ProductNeeds,
    ProfileSkill,
    Roadmap,
    RoadmapTarget,
    Step,
    TargetCompany,
    WebSession,
)
from app.utc import UtcDatetime


class ExportedSkill(BaseModel):
    """A skill of the skill graph or a custom skill, by name; one of the IDs is set."""

    name: str = Field(description="After the names of its parents.")
    skill_id: int | None = None
    custom_skill_id: int | None = None


class ExportedDeveloper(BaseModel):
    display_name: str
    email: str | None = Field(description="Of a profile in local mode; else see `account`.")
    preferred_model: str | None
    runway_end: date | None
    runway_set_on: date | None


class ExportedSession(BaseModel):
    """One signed-in browser. The value in its cookie is not exported, nor its hash."""

    created_at: UtcDatetime
    last_used_at: UtcDatetime
    expires_at: UtcDatetime


class ExportedAssistant(BaseModel):
    """One time you let an assistant use your data. A removed one stays listed: Waystack keeps it
    to go on refusing the assistant."""

    name: str
    client_id: str
    grant_id: str = Field(description="The approval's ID at the sign-in service.")
    first_used_at: UtcDatetime
    last_used_at: UtcDatetime
    removed_at: UtcDatetime | None


class ExportedAccount(BaseModel):
    """The keyed fingerprint of the email is not exported: it only repeats the email. Nor is
    whether the email of the last sign-in was refused: "Your account" says so."""

    issuer: str
    subject: str = Field(description="Your ID at the sign-in service.")
    email: str
    email_verified_at: UtcDatetime
    created_at: UtcDatetime
    last_sign_in_at: UtcDatetime
    last_active_at: UtcDatetime
    github_imports: int = Field(description="In the hour that began at `github_imports_since`.")
    github_imports_since: UtcDatetime | None
    sessions: list[ExportedSession]


class ExportedProfileSkill(BaseModel):
    skill: ExportedSkill
    level: Level
    years: int
    source: SkillSource


class ExportedDomain(BaseModel):
    domain: str
    years: int


class ExportedGoal(BaseModel):
    text: str
    type: GoalType
    source: GoalSource
    template_id: str | None
    purpose: Purpose | None
    project_description: str | None
    ai_unavailable_reason: str | None


class ExportedRoadmapSettings(BaseModel):
    hours_per_week: int
    target_date: date | None
    buffer_weeks: int | None
    target_domain: str | None
    market_min_posts: int | None
    preferred_format: LearningFormat


class ExportedFollowUp(BaseModel):
    question: str
    answer: str


class ExportedTarget(BaseModel):
    skill: ExportedSkill
    level: Level
    priority: int


class ExportedAdjustment(BaseModel):
    kind: AdjustmentKind
    skill: ExportedSkill
    level: Level | None
    created_at: UtcDatetime


class ExportedCompany(BaseModel):
    name: str
    domain: str | None
    board: str | None


class ExportedPost(BaseModel):
    company: str
    title: str
    site: str
    published: date | None
    url: str
    skills: list[ExportedSkill]
    nice_to_have: list[ExportedSkill]
    unknown_skills: list[str] = Field(description="Named by the post, known to no skill list.")
    unknown_nice_to_have: list[str]


class ExportedCompanyPosts(BaseModel):
    company: str
    search_failed: bool
    posts: list[ExportedPost]


class ExportedMarketSnapshot(BaseModel):
    taken_on: date
    scope: SearchScope
    searched_domain: str | None
    target_domain: str | None
    query: str
    widened: bool
    posts: list[ExportedPost]
    target_company_posts: list[ExportedCompanyPosts]


class ExportedNeed(BaseModel):
    """A need that is in no skill list has only a name."""

    name: str
    skill: ExportedSkill | None


class ExportedProductNeeds(BaseModel):
    taken_on: date
    description: str
    most_needed_first: list[ExportedNeed]


class ExportedResource(BaseModel):
    title: str
    url: str


class ExportedStep(BaseModel):
    position: int
    skill: ExportedSkill
    current_level: Level | None
    target_level: Level
    status: StepStatus
    objective: str
    checkpoint: str
    why_now: str
    ai_pairing_tip: str | None
    resources: list[ExportedResource]
    estimate_hours: int
    estimate_weeks: int
    text_source: TextSource
    resources_source: TextSource


class ExportedChange(BaseModel):
    skill: ExportedSkill
    target_level: Level
    kind: ChangeKind
    reason: ChangeReason
    implied_for: ExportedSkill | None
    before_percent: int | None
    after_percent: int | None
    before_rank: int | None
    after_rank: int | None


class ExportedPathVersion(BaseModel):
    number: int
    created_at: UtcDatetime
    summary: str | None
    summary_source: TextSource
    ai_unavailable_reason: str | None
    steps: list[ExportedStep]
    changes: list[ExportedChange]


class ExportedEvidence(BaseModel):
    """One attempt at a checkpoint, with its review."""

    skill: ExportedSkill
    text: str
    link: str | None
    link_read: bool | None
    ai_use: str | None
    verdict: Verdict | None
    hint: str | None
    ai_available: bool
    created_at: UtcDatetime


class ExportedRoadmap(BaseModel):
    is_active: bool
    goal: ExportedGoal
    settings: ExportedRoadmapSettings
    follow_ups: list[ExportedFollowUp]
    targets: list[ExportedTarget]
    gap_adjustments: list[ExportedAdjustment]
    target_companies: list[ExportedCompany]
    market_snapshot: ExportedMarketSnapshot | None
    product_needs: ExportedProductNeeds | None
    path_versions: list[ExportedPathVersion]
    evidence: list[ExportedEvidence]


class ExportedPaidCall(BaseModel):
    """One AI or search call made for you. What was asked and answered is not kept."""

    kind: str
    provider: str
    model: str
    status: str
    highest_cost_usd: Decimal | None
    cost_usd: Decimal | None
    started_at: UtcDatetime
    settled_at: UtcDatetime | None


class DataExport(BaseModel):
    """Everything Waystack holds of one developer."""

    format_version: Literal[1] = 1
    exported_at: UtcDatetime
    developer: ExportedDeveloper
    account: ExportedAccount | None = Field(description="None in local mode.")
    connected_assistants: list[ExportedAssistant]
    custom_skills: list[ExportedSkill]
    skill_profile: list[ExportedProfileSkill]
    domain_experience: list[ExportedDomain]
    roadmaps: list[ExportedRoadmap]
    ai_usage: list[ExportedPaidCall]


def export_filename(now: datetime) -> str:
    return f"waystack-export-{now:%Y-%m-%d}.json"


class _Skills:
    """Names skills, the custom ones among the developer's own."""

    def __init__(self, session: Session, graph: SkillGraph, developer: Developer) -> None:
        self._graph = graph
        self.custom = [
            ExportedSkill(name=row.name, custom_skill_id=row.id)
            for row in session.exec(
                select(CustomSkill)
                .where(CustomSkill.developer_id == developer.id)
                .order_by(col(CustomSkill.id))
            )
        ]
        self._by_id = {skill.custom_skill_id: skill for skill in self.custom}

    def __call__(self, key: SkillKey) -> ExportedSkill:
        if not isinstance(key, CustomSkillRef):
            # A damaged database may hold an ID that the graph lacks: the rest still counts.
            name = self._graph.path_label(key) if key in self._graph else ""
            return ExportedSkill(name=name, skill_id=key)
        # Unknown: made by another request after the names were read, or a damaged database.
        unknown = ExportedSkill(name="(unknown)", custom_skill_id=key.id)
        return self._by_id.get(key.id, unknown)

    def each(self, keys: Iterable[SkillKey]) -> list[ExportedSkill]:
        return sorted(map(self, keys), key=lambda skill: skill.name.casefold())


class _RoadmapExporter:
    """The parts of a roadmap, read from its tables."""

    def __init__(self, session: Session, skills: _Skills) -> None:
        self._session = session
        self._skills = skills

    def roadmap(self, roadmap: Roadmap) -> ExportedRoadmap:
        session, own = self._session, roadmap.id
        adjustments = session.exec(
            select(GapAdjustment)
            .where(GapAdjustment.roadmap_id == own)
            .order_by(col(GapAdjustment.id))
        )
        companies = session.exec(
            select(TargetCompany)
            .where(TargetCompany.roadmap_id == own)
            .order_by(col(TargetCompany.id))
        )
        versions = session.exec(
            select(PathVersion)
            .where(PathVersion.roadmap_id == own)
            .order_by(col(PathVersion.number))
        )
        evidence = session.exec(
            select(EvidenceSubmission)
            .where(EvidenceSubmission.roadmap_id == own)
            .order_by(col(EvidenceSubmission.id))
        )
        snapshot = session.exec(
            select(MarketSnapshot).where(MarketSnapshot.roadmap_id == own)
        ).first()
        needs = session.exec(select(ProductNeeds).where(ProductNeeds.roadmap_id == own)).first()
        return ExportedRoadmap(
            is_active=roadmap.is_active,
            goal=ExportedGoal(
                text=roadmap.goal_text,
                type=roadmap.goal_type,
                source=roadmap.goal_source,
                template_id=roadmap.template_id,
                purpose=roadmap.purpose,
                project_description=roadmap.project_description,
                ai_unavailable_reason=roadmap.ai_unavailable_reason,
            ),
            settings=ExportedRoadmapSettings.model_validate(roadmap, from_attributes=True),
            follow_ups=[
                ExportedFollowUp(question=row.question, answer=row.answer)
                for row in roadmap.follow_ups
            ],
            targets=[self._target(row) for row in roadmap.targets],
            gap_adjustments=[
                ExportedAdjustment(
                    kind=row.kind,
                    skill=self._skills(row.skill),
                    level=row.level,
                    created_at=row.created_at,
                )
                for row in adjustments
            ],
            target_companies=[
                ExportedCompany(name=row.name, domain=row.domain, board=row.board)
                for row in companies
            ],
            market_snapshot=self._snapshot(snapshot) if snapshot else None,
            product_needs=self._needs(needs) if needs else None,
            path_versions=[self._version(row) for row in versions],
            evidence=[self._evidence(row) for row in evidence],
        )

    def _target(self, row: RoadmapTarget) -> ExportedTarget:
        return ExportedTarget(skill=self._skills(row.skill), level=row.level, priority=row.priority)

    def _post(self, post: Post) -> ExportedPost:
        return ExportedPost(
            company=post.company,
            title=post.title,
            site=post.site,
            published=post.published,
            url=post.url,
            skills=self._skills.each(post.skills),
            nice_to_have=self._skills.each(post.nice),
            unknown_skills=list(post.candidates),
            unknown_nice_to_have=list(post.nice_candidates),
        )

    def _snapshot(self, row: MarketSnapshot) -> ExportedMarketSnapshot:
        return ExportedMarketSnapshot(
            taken_on=row.taken_on,
            scope=row.scope,
            searched_domain=row.domain,
            target_domain=row.target_domain,
            query=row.query,
            widened=row.widened,
            posts=[self._post(post) for post in row.kept_posts()],
            target_company_posts=[
                ExportedCompanyPosts(
                    company=group.company,
                    search_failed=group.failed,
                    posts=[self._post(post) for post in group.posts],
                )
                for group in row.company_groups()
            ],
        )

    def _needs(self, row: ProductNeeds) -> ExportedProductNeeds:
        needs: list[ExportedNeed] = []
        for need in row.ranked():
            skill = None if isinstance(need, NewSkill) else self._skills(need)
            name = need.name if isinstance(need, NewSkill) else self._skills(need).name
            needs.append(ExportedNeed(name=name, skill=skill))
        return ExportedProductNeeds(
            taken_on=row.taken_on, description=row.description, most_needed_first=needs
        )

    def _version(self, row: PathVersion) -> ExportedPathVersion:
        return ExportedPathVersion(
            number=row.number,
            created_at=row.created_at,
            summary=row.summary,
            summary_source=row.summary_source,
            ai_unavailable_reason=row.ai_unavailable_reason,
            steps=[self._step(step) for step in row.steps],
            changes=[self._change(change) for change in row.changes],
        )

    def _step(self, row: Step) -> ExportedStep:
        return ExportedStep(
            position=row.position,
            skill=self._skills(row.skill),
            current_level=row.current_level,
            target_level=row.target_level,
            status=row.status,
            objective=row.objective,
            checkpoint=row.checkpoint,
            why_now=row.why_now,
            ai_pairing_tip=row.ai_tip,
            resources=[ExportedResource.model_validate(link) for link in row.resources],
            estimate_hours=row.estimate_hours,
            estimate_weeks=row.estimate_weeks,
            text_source=row.text_source,
            resources_source=row.resources_source,
        )

    def _change(self, row: PathChange) -> ExportedChange:
        return ExportedChange(
            skill=self._skills(row.skill),
            target_level=row.target_level,
            kind=row.kind,
            reason=row.reason,
            implied_for=None if row.implied_for is None else self._skills(row.implied_for),
            before_percent=row.before_percent,
            after_percent=row.after_percent,
            before_rank=row.before_rank,
            after_rank=row.after_rank,
        )

    def _evidence(self, row: EvidenceSubmission) -> ExportedEvidence:
        return ExportedEvidence(
            skill=self._skills(row.skill),
            text=row.text,
            link=row.link,
            link_read=row.link_read,
            ai_use=row.ai_use,
            verdict=row.verdict,
            hint=row.hint,
            ai_available=row.ai_available,
            created_at=row.created_at,
        )


def _account(session: Session, developer: Developer) -> ExportedAccount | None:
    account = session.get(Account, developer.id)
    if account is None:
        return None
    sessions = session.exec(
        select(WebSession)
        .where(WebSession.developer_id == developer.id)
        .order_by(col(WebSession.created_at))
    )
    return ExportedAccount(
        **account.model_dump(exclude={"developer_id", "email_fingerprint", "email_refusal"}),
        sessions=[ExportedSession.model_validate(row, from_attributes=True) for row in sessions],
    )


def _paid_call(row: LedgerEntry) -> ExportedPaidCall:
    return ExportedPaidCall(
        kind=row.kind,
        provider=row.provider,
        model=row.model,
        status=row.status,
        highest_cost_usd=row.reserved,
        cost_usd=row.cost,
        started_at=row.reserved_at,
        settled_at=row.settled_at,
    )


def export_data(
    session: Session, graph: SkillGraph, developer: Developer, *, now: datetime
) -> DataExport:
    """The developer's data as stored now. It only reads: no path is re-planned, and nothing
    is asked of the AI."""
    skills = _Skills(session, graph, developer)
    of_roadmap = _RoadmapExporter(session, skills)
    profile = session.exec(
        select(ProfileSkill)
        .where(ProfileSkill.developer_id == developer.id)
        .order_by(col(ProfileSkill.id))
    )
    domains = session.exec(
        select(DomainExperience)
        .where(DomainExperience.developer_id == developer.id)
        .order_by(col(DomainExperience.id))
    )
    roadmaps = session.exec(
        select(Roadmap).where(Roadmap.developer_id == developer.id).order_by(col(Roadmap.id))
    ).all()
    calls = session.exec(
        select(LedgerEntry)
        .where(LedgerEntry.developer_id == developer.id)
        .order_by(col(LedgerEntry.reserved_at))
    )
    approvals = session.exec(
        select(AssistantApproval)
        .where(AssistantApproval.developer_id == developer.id)
        .order_by(col(AssistantApproval.id))
    )
    return DataExport(
        exported_at=now,
        developer=ExportedDeveloper.model_validate(developer, from_attributes=True),
        account=_account(session, developer),
        connected_assistants=[
            ExportedAssistant(name=assistant_name(row.client_id), **row.model_dump())
            for row in approvals
        ],
        custom_skills=skills.custom,
        skill_profile=[
            ExportedProfileSkill(
                skill=skills(row.skill), level=row.level, years=row.years, source=row.source
            )
            for row in profile
        ],
        domain_experience=[ExportedDomain(domain=row.domain, years=row.years) for row in domains],
        roadmaps=[of_roadmap.roadmap(row) for row in roadmaps],
        ai_usage=[_paid_call(row) for row in calls],
    )
