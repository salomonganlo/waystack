"""Two invented developers with data in every table, for tests of who can see or change what.

Every text of a developer holds their marker, whoever wrote it (they, the AI or a web page),
so that a text of one that reaches the other cannot be missed. Both also have the custom skill
`COMMON_SKILL`, each in a spelling of their own (`SignedIn.spelling`).
"""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Self, cast

import httpx2
from fastapi import FastAPI
from sqlalchemy import Engine, Table
from sqlmodel import Session, SQLModel, col, select

from app.config import ModelChoice
from app.domain.enrichment import ChangeSummary, StepText
from app.domain.evidence import ReviewAnswer, Verdict
from app.domain.follow_ups import FollowUpQuestions, QuestionKind, SuggestedQuestion
from app.domain.goal_interpretation import GoalInterpretation, SuggestedTarget
from app.domain.market import PostSkill, PostSkills, Requirement
from app.domain.path import StepStatus
from app.domain.product_needs import ProductNeedsAnswer
from app.domain.profile import Level
from app.models import (
    AssistantApproval,
    CustomSkill,
    Developer,
    DomainExperience,
    EvidenceSubmission,
    GapAdjustment,
    PathVersion,
    ProfileSkill,
    Roadmap,
    Step,
    TargetCompany,
)
from tests.conftest import (
    CsrfTestClient,
    FakeChatModel,
    FakeMarketSearch,
    FakeSearch,
    found,
    hiring_page_results,
    job_post_results,
    use_chat_models,
    use_market_search,
    use_resource_search,
)
from tests.hosted import FakeSignInService, sign_in

PYTHON, API, REST_API, SQL, POSTGRESQL = 75, 221, 377, 92, 14  # skills of the skill graph
DOCKER, FASTAPI = 13, 430

COMMON_SKILL = "common lang"
"""A custom skill both developers have; the AI and the web spell it this way."""

MODELS = (
    ModelChoice(provider="anthropic", model="test-first"),
    ModelChoice(provider="anthropic", model="test-second"),
)

type Rows = dict[str, list[dict[str, Any]]]
"""The rows of each table, by table name."""


# --- What the outside world answers ----------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Outside:
    """The fakes that answer one developer's requests; they keep what they were sent."""

    model: FakeChatModel
    resources: FakeSearch
    market: FakeMarketSearch

    @classmethod
    def naming(cls, marker: str, skill: str) -> Self:
        """Every text the AI and the web give holds `marker`; job posts, product needs and
        goals also name `skill` and `COMMON_SKILL`, which are not in the skill graph. The job
        posts are fewer than a market check wants, so it searches every domain it knows of the
        developer."""
        answers = [
            StepText(
                objective=f"{marker} objective",
                checkpoint=f"{marker} checkpoint",
                why_now=f"{marker} why now",
                ai_tip=f"{marker} tip",
            ),
            ChangeSummary(summary=f"{marker} summary."),
            ReviewAnswer(verdict=Verdict.NOT_YET, hint=f"{marker} hint"),
            FollowUpQuestions(
                questions=[
                    SuggestedQuestion(text=f"{marker} question?", kind=QuestionKind.SHORT_TEXT)
                ]
            ),
            GoalInterpretation(
                targets=[
                    SuggestedTarget(skill_id=FASTAPI, level="Beginner"),
                    SuggestedTarget(custom_skill=skill, level="Beginner", priority=2),
                    SuggestedTarget(custom_skill=COMMON_SKILL, level="Beginner", priority=3),
                ]
            ),
            ProductNeedsAnswer(needs=["FastAPI", skill, COMMON_SKILL, f"{marker} need"]),
            PostSkills(
                skills=[
                    PostSkill(name=name, requirement=Requirement.REQUIRED)
                    for name in ("Python", skill, COMMON_SKILL, f"{marker} candidate")
                ]
            ),
        ]
        return cls(
            FakeChatModel(answers=answers),
            FakeSearch(found([(f"{marker} resource", f"https://docs.example.com/{marker}")])),
            FakeMarketSearch(
                job_post_results(12, {"Python": 12, "FastAPI": 6, skill: 12}, company=marker),
                by_query={f"{marker} Corp": hiring_page_results(f"{marker}board", 2, [skill])},
            ),
        )

    def answer(self, client: CsrfTestClient) -> None:
        """Answer every request to the client's app from now on; the app's own ledger notes
        the AI calls."""
        ledger = cast(FastAPI, client.app).state.chat_models.meter
        use_chat_models(client, *(self.model for _ in MODELS), choices=MODELS, meter=ledger)
        use_resource_search(client, self.resources)
        use_market_search(client, self.market)

    def was_sent(self) -> str:
        """Everything the AI and the searches were sent."""
        return "\n".join([*self.model.received, *self.resources.queries, *self.market.queries])


# --- The developers --------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class SignedIn:
    """One developer, signed in on a browser of their own."""

    marker: str
    id: int
    client: CsrfTestClient
    spelling: str  # how they typed `COMMON_SKILL`
    role_roadmap: int  # from a goal template, ordered by market demand
    project_roadmap: int  # from a free-text goal, ordered by product needs

    @property
    def assistant(self) -> dict[str, str]:
        """What the tokens of the assistant they connected say of it."""
        return _assistant(self.marker)

    @property
    def custom_skill(self) -> str:
        return _custom_skill(self.marker)

    def ids(self, table: type[SQLModel]) -> list[int]:
        """The ID of each thing of theirs in `table`; for a path version, its number."""
        roadmaps = select(Roadmap.id).where(Roadmap.developer_id == self.id)
        versions = select(PathVersion.id).where(col(PathVersion.roadmap_id).in_(roadmaps))
        queries = {
            Roadmap: roadmaps,
            PathVersion: select(PathVersion.number).where(
                col(PathVersion.roadmap_id).in_(roadmaps)
            ),
            Step: select(Step.id).where(col(Step.path_version_id).in_(versions)),
            GapAdjustment: select(GapAdjustment.id).where(
                col(GapAdjustment.roadmap_id).in_(roadmaps)
            ),
            TargetCompany: select(TargetCompany.id).where(
                col(TargetCompany.roadmap_id).in_(roadmaps)
            ),
            EvidenceSubmission: select(EvidenceSubmission.id).where(
                col(EvidenceSubmission.roadmap_id).in_(roadmaps)
            ),
            ProfileSkill: select(ProfileSkill.id).where(ProfileSkill.developer_id == self.id),
            DomainExperience: select(DomainExperience.id).where(
                DomainExperience.developer_id == self.id
            ),
            CustomSkill: select(CustomSkill.id).where(CustomSkill.developer_id == self.id),
            AssistantApproval: select(AssistantApproval.id).where(
                AssistantApproval.developer_id == self.id
            ),
        }
        with Session(engine_of(self.client)) as session:
            return sorted({found for found in session.exec(queries[table]) if found is not None})

    def usable_id(self, table: type[SQLModel], roadmap: int) -> int:
        """The ID of a thing of theirs that a valid request about `roadmap` can name."""
        with Session(engine_of(self.client)) as session:
            latest = session.exec(
                select(PathVersion)
                .where(PathVersion.roadmap_id == roadmap)
                .order_by(col(PathVersion.number).desc())
            ).first()
            assert latest is not None
            of_roadmap = {
                Roadmap: roadmap,
                PathVersion: latest.number,
                Step: next(s.id for s in latest.steps if s.status is StepStatus.PENDING),
                GapAdjustment: session.exec(
                    select(GapAdjustment.id).where(GapAdjustment.roadmap_id == roadmap)
                ).first(),
                TargetCompany: session.exec(
                    select(TargetCompany.id).where(TargetCompany.roadmap_id == roadmap)
                ).first(),
                CustomSkill: session.exec(  # not the baseline skill, which nobody can exclude
                    select(CustomSkill.id).where(
                        CustomSkill.developer_id == self.id, CustomSkill.name == self.custom_skill
                    )
                ).first(),
            }
        usable = of_roadmap[table] if table in of_roadmap else self.ids(table)[0]
        assert usable is not None, f"{self.marker} has no {table.__name__} in roadmap {roadmap}"
        return usable


def _custom_skill(marker: str) -> str:
    return f"{marker} Lang"


def _assistant(marker: str) -> dict[str, str]:
    return {
        "client_id": f"https://assistant.example.com/{marker}.json",
        "waystack_grant": f"{marker} grant",
        "waystack_grant_type": "authorization_code",
    }


def engine_of(client: CsrfTestClient) -> Engine:
    return cast(FastAPI, client.app).state.engine


def _done(response: httpx2.Response) -> httpx2.Response:
    assert response.status_code < 400, (response.request.url, response.status_code, response.text)
    return response


@dataclass(frozen=True, slots=True)
class Answers:
    """What a developer answers where a marker cannot go. The two differ in each, so that one
    written over the other shows."""

    level: Level
    years: int
    runway: str
    model: ModelChoice
    spelling: str  # of `COMMON_SKILL`
    known: tuple[int, ...] = ()  # skills they are a beginner in
    path_changes: int = 1  # each makes a path version
    domains: tuple[str, ...] = ()  # worked in, besides the one with the marker
    templates: tuple[str, ...] = ()  # goals with a roadmap, besides the two all have


def sign_up(
    client: CsrfTestClient,
    marker: str,
    answers: Answers,
    service: FakeSignInService | None = None,
) -> SignedIn:
    """Make a developer with data in every table, through the app: in the profile
    picker, or by signing in to the hosted site through `service`. Only their connected assistant
    is written directly: it calls the MCP process, and local mode has none. The latest path
    version of their role roadmap has a step the AI has not written yet; their project
    roadmap, whose goal holds the marker, is the active one."""
    skill = _custom_skill(marker)
    Outside.naming(marker, skill).answer(client)

    def send(method: str, path: str, **body: object) -> httpx2.Response:
        return _done(client.request(method, f"/api/v1{path}", json=body or None))

    rating = {"level": answers.level.value, "years": answers.years}
    beginner = {"level": "Beginner", "years": 1}
    name, email = f"{marker} Example", f"{marker}@example.com"
    if service is None:
        send("POST", "/developers", display_name=name, email=email)
    else:
        person = {"sub": marker, "name": name, "email": email, "email_verified": True}
        _done(sign_in(client, service, person, prove=True))  # else they could not delete it
    for known in (PYTHON, API, REST_API, SQL, POSTGRESQL):  # a short path makes fast tests
        send("POST", "/profile/skills", skill_id=known, **rating)
    for known in answers.known:
        send("POST", "/profile/skills", skill_id=known, **beginner)
    for custom in (skill, answers.spelling):
        send("POST", "/profile/custom-skills", name=custom, **beginner)
    for domain in (f"{marker} experience", *answers.domains):
        send("POST", "/profile/domains", domain=domain, years=answers.years)
    send("PUT", "/profile/runway", duration=answers.runway)
    send("PUT", "/profile/preferred-model", preferred_model=answers.model.name)

    def plan(roadmap: str) -> None:
        """Store the path version of what the roadmap needs now."""
        send("GET", f"{roadmap}/path")

    def new_roadmap(path: str, **goal: object) -> str:
        made = send("POST", path, **goal).json()
        plan(f"/roadmaps/{made['id']}")
        return f"/roadmaps/{made['id']}"

    for template in answers.templates:
        new_roadmap("/roadmaps", template_id=template, target_domain=f"{marker} domain")
    project = new_roadmap(
        "/roadmaps/free-text",
        goal=f"{marker} project",
        goal_type="project",
        follow_ups=[{"question": f"{marker} question?", "answer": f"{marker} answer"}],
    )
    send("PUT", f"{project}/product-needs/description", description=f"{marker} description")
    send("POST", f"{project}/product-needs")
    plan(project)

    page = new_roadmap(
        "/roadmaps",
        template_id="python-backend",
        target_domain=f"{marker} domain",
        follow_ups=[{"question": f"{marker} role question?", "answer": f"{marker} role answer"}],
    )
    send("POST", f"{page}/target-companies", name=f"{marker} Corp", board=f"{marker}board")
    send("POST", f"{page}/market")
    for custom in (skill, answers.spelling):
        send("POST", f"{page}/gap/additions", name=custom, level="Expert")
    send("POST", f"{page}/gap/exclusions", skill_id=DOCKER)
    plan(page)
    with Session(engine_of(client)) as session:
        developer_id = session.exec(
            select(Developer.id).where(Developer.display_name == f"{marker} Example")
        ).one()
    assert developer_id is not None
    role = _roadmap_id(page)
    developer = SignedIn(marker, developer_id, client, answers.spelling, role, _roadmap_id(project))

    evidence = f"{marker} evidence: what I built, and how I tested that it works."
    link, ai_use = f"https://example.com/{marker}", f"{marker} used AI"
    first = f"{page}/steps/{developer.usable_id(Step, role)}"
    send("POST", f"{first}/evidence", text=evidence, link=link, ai_use=ai_use)
    send("POST", f"{first}/completion")
    second = f"{page}/steps/{developer.usable_id(Step, role)}"
    send("POST", f"{second}/evidence", text=evidence)
    send("POST", f"{page}/path/enrichment")
    for level in list(Level)[: answers.path_changes]:
        send("POST", f"{page}/gap/additions", name="Java", level=level.value)
        plan(page)
    send("POST", f"{project}/activation")
    with Session(engine_of(client)) as session:
        now, says = datetime.now(UTC), developer.assistant
        session.add(
            AssistantApproval(
                developer_id=developer_id,
                client_id=says["client_id"],
                grant_id=says["waystack_grant"],
                first_used_at=now,
                last_used_at=now,
            )
        )
        session.commit()
    return developer


def _roadmap_id(url: str) -> int:
    return int(url.rsplit("/", 1)[1])


# --- Their rows ------------------------------------------------------------------------------


def _tables() -> Sequence[Table]:
    return SQLModel.metadata.sorted_tables  # a table comes after those it points at


def dump(engine: Engine) -> Rows:
    """Every row of every table."""
    with engine.connect() as connection:
        return {
            table.name: [
                dict(row)
                for row in connection.execute(
                    table.select().order_by(*table.primary_key.columns)
                ).mappings()
            ]
            for table in _tables()
        }


def restore(engine: Engine, rows: Rows) -> None:
    """Make the database hold exactly `rows` again."""
    with engine.begin() as connection:
        for table in reversed(_tables()):
            connection.execute(table.delete())
        for table in _tables():
            if rows[table.name]:
                connection.execute(table.insert(), rows[table.name])


def rows_of(developer: SignedIn, rows: Rows) -> Rows:
    """The developer's own rows: theirs, and those that point at one of theirs."""
    owned: Rows = {}
    for table in _tables():
        parents: Mapping[str, set[Any]] = {
            key.parent.name: {row[key.column.name] for row in owned[key.column.table.name]}
            for key in table.foreign_keys
        }
        owned[table.name] = [
            row
            for row in rows[table.name]
            if (table.name == "developer" and row["id"] == developer.id)
            or any(row[column] in ids for column, ids in parents.items())
        ]
    return owned


HOSTED_TABLES = frozenset({"account", "web_session"})
"""Tables only the hosted site fills: in local mode nobody signs in."""

SHARED_TABLES = frozenset({"account_deletion", "budget_warning"})
"""Tables whose rows belong to no developer: a deletion record, which outlives its developer, and
the warnings about the site's budget. A table that belongs here holds nothing a developer typed."""
