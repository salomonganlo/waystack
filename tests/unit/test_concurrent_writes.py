"""Two requests write to the same roadmap at once (#258). SQLite runs one writer at a time; on
Postgres both transactions are open together, so these run there (`make test-postgres`)."""

import threading
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor, wait
from datetime import UTC, date, datetime
from functools import partial
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine, delete, event, text, update
from sqlalchemy.exc import IntegrityError, OperationalError
from sqlmodel import Session, col, create_engine, select

from app.agent.evidence_review import Checkpoint, EvidenceReview
from app.agent.graph import GoalPlan
from app.agent.market import MarketBrief
from app.config import PROJECT_ROOT
from app.db import connect_args, migrate_to_head
from app.domain.evidence import Evidence, Review, Verdict
from app.domain.gap import CustomSkillRef, GapAdjustment
from app.domain.goal_interpretation import GoalTarget
from app.domain.goal_templates import load_goal_templates
from app.domain.market import CompanyPosts, MarketCheck, Post, SearchScope
from app.domain.path import StepStatus
from app.domain.profile import GoalType, Level
from app.domain.replan import ChangeReason
from app.domain.skill_graph import SkillGraph, load_skill_graph
from app.domain.target_companies import MAX_TARGET_COMPANIES, TOO_MANY_COMPANIES, NamedCompany
from app.evidence import PendingReview, store_review
from app.github_import import Confirmation, Outcome, ProfileChanged, confirm_skills
from app.goals import (
    FreeTextGoal,
    RoadmapAnswers,
    new_free_text_roadmap,
    new_template_roadmap,
    template_roadmap,
)
from app.llm.failures import AIResult
from app.models import (
    CustomSkill,
    Developer,
    DomainExperience,
    EvidenceSubmission,
    MarketSnapshot,
    PathVersion,
    ProductNeeds,
    ProfileSkill,
    Roadmap,
    RoadmapTarget,
    Step,
    TargetCompany,
)
from app.models import GapAdjustment as StoredAdjustment
from app.profile_settings import domain_rows, find_domain, remove_domain_experience, store_domain
from app.roadmap_settings import set_project_description, set_target_domain
from app.roadmaps import Refusal, Roadmaps
from app.running_checks import Claimed, claim_check
from app.skill_profile import SkillRating, custom_skill_named
from tests.acceptance.test_cap_profile import create_developer
from tests.databases import another_connection, first_writes_together, needs_postgres

pytestmark = needs_postgres

TODAY = date(2026, 12, 7)


@pytest.fixture(scope="module")
def graph() -> SkillGraph:
    return load_skill_graph(PROJECT_ROOT / "skills.json")


@pytest.fixture
def engine(database_url: str) -> Iterator[Engine]:
    engine = create_engine(database_url, connect_args=connect_args(database_url, 10))
    migrate_to_head(engine)
    yield engine
    engine.dispose()


def new_roadmap(graph: SkillGraph, *names: str, active: bool = True) -> Roadmap:
    skills = [skill for name in names if (skill := graph.find_by_name(name))]
    assert len(skills) == len(names)
    return Roadmap(
        developer_id=1,
        goal_type=GoalType.ROLE,
        goal_text="Goal",
        is_active=active,
        targets=[
            RoadmapTarget(skill_id=skill.id, level=Level.BEGINNER, priority=1) for skill in skills
        ],
    )


@pytest.fixture
def roadmap_id(engine: Engine, graph: SkillGraph) -> int:
    """The active roadmap of developer 1, planned as path version 1."""
    with Session(engine) as session:
        developer = Developer(display_name="Dev", email="dev@example.com")
        session.add(developer)
        session.commit()
        assert developer.id == 1  # the first row of a new database
        roadmap = new_roadmap(graph, "Git", "Docker")
        session.add(roadmap)
        session.commit()
        Roadmaps(session, graph, developer).current_path(roadmap)
        assert roadmap.id is not None
        return roadmap.id


def at_once[T](
    engine: Engine,
    graph: SkillGraph,
    *requests: Callable[[Roadmaps], T],
    in_order: bool = False,
) -> list[T]:
    """Each request in a thread and session of its own, as the app runs them; all have read
    before any writes. With `in_order` the first one also writes first, and the others start to
    write while its transaction is open. An error in one fails the test."""
    this_thread = threading.local()

    def leads() -> bool:
        return this_thread.request is requests[0]

    def run(request: Callable[[Roadmaps], T]) -> T:
        this_thread.request = request
        return in_session(engine, graph, request)

    with (
        first_writes_together(engine, len(requests), leads=leads if in_order else None),
        ThreadPoolExecutor(max_workers=len(requests)) as pool,
    ):
        return list(pool.map(run, requests))


def in_session[T](engine: Engine, graph: SkillGraph, request: Callable[[Roadmaps], T]) -> T:
    with Session(engine) as session:
        return request(Roadmaps(session, graph, session.get_one(Developer, 1)))


def completing(roadmap_id: int, position: int) -> Callable[[Roadmaps], Refusal | None]:
    """Complete the step at `position` of path version 1."""

    def request(roadmaps: Roadmaps) -> Refusal | None:
        version = roadmaps.version(roadmaps.session.get_one(Roadmap, roadmap_id), 1)
        assert version is not None
        return roadmaps.complete(version.steps[position - 1], StepStatus.DONE_SELF_REPORTED)

    return request


def version_numbers(engine: Engine, roadmap_id: int) -> list[int]:
    with Session(engine) as session:
        return sorted(
            session.exec(select(PathVersion.number).where(PathVersion.roadmap_id == roadmap_id))
        )


def test_one_step_completed_twice_at_once_makes_one_version(
    engine: Engine, graph: SkillGraph, roadmap_id: int
) -> None:
    complete = completing(roadmap_id, 1)

    answers = at_once(engine, graph, complete, complete)

    assert sorted(answers, key=str) == [None, Refusal.ALREADY_DONE]
    assert version_numbers(engine, roadmap_id) == [1, 2]
    with Session(engine) as session:
        assert len(session.exec(select(ProfileSkill)).all()) == 1


def test_of_two_steps_completed_at_once_the_refused_one_leaves_nothing_behind(
    engine: Engine, graph: SkillGraph, roadmap_id: int
) -> None:
    answers = at_once(engine, graph, completing(roadmap_id, 1), completing(roadmap_id, 2))

    assert sorted(answers, key=str) == [None, Refusal.STALE_STEP]
    assert version_numbers(engine, roadmap_id) == [1, 2]
    with Session(engine) as session:
        raised = [row.skill_id for row in session.exec(select(ProfileSkill))]
        latest = session.exec(select(PathVersion).where(PathVersion.number == 2)).one()
        assert raised == [step.skill_id for step in latest.steps if step.is_done]


def test_two_views_that_re_plan_at_once_show_the_same_new_version(
    engine: Engine, graph: SkillGraph, roadmap_id: int
) -> None:
    git = graph.find_by_name("Git")
    assert git is not None
    with Session(engine) as session:
        session.add(ProfileSkill(developer_id=1, skill_id=git.id, level=Level.EXPERT, years=9))
        session.commit()

    def view(roadmaps: Roadmaps) -> int:
        return roadmaps.current_path(roadmaps.session.get_one(Roadmap, roadmap_id)).number

    assert at_once(engine, graph, view, view) == [2, 2]
    assert version_numbers(engine, roadmap_id) == [1, 2]


def test_two_roadmaps_activated_at_once_leave_one_active_and_neither_fails(
    engine: Engine, graph: SkillGraph, roadmap_id: int
) -> None:
    with Session(engine) as session:
        others = [new_roadmap(graph, "Git", active=False) for _ in range(2)]
        session.add_all(others)
        session.commit()
        ids = [roadmap.id for roadmap in others]

    def activating(other: int | None) -> Callable[[Roadmaps], None]:
        return lambda roadmaps: roadmaps.activate(roadmaps.session.get_one(Roadmap, other))

    at_once(engine, graph, *map(activating, ids))

    with Session(engine) as session:
        (active,) = session.exec(select(Roadmap.id).where(col(Roadmap.is_active)))
    assert active in ids


def test_of_two_enrichments_claimed_at_once_one_may_run(
    engine: Engine, graph: SkillGraph, roadmap_id: int
) -> None:
    def claim(roadmaps: Roadmaps) -> int | None:
        version = roadmaps.version(roadmaps.session.get_one(Roadmap, roadmap_id), 1)
        assert version is not None
        return roadmaps.claim_enrichment(version)

    assert sorted(at_once(engine, graph, claim, claim), key=str) == [1, None]


def test_the_same_company_added_twice_at_once_is_stored_once(
    engine: Engine, graph: SkillGraph, roadmap_id: int
) -> None:
    def add(roadmaps: Roadmaps) -> str | None:
        roadmap = roadmaps.session.get_one(Roadmap, roadmap_id)
        return roadmaps.add_target_company(roadmap, "CareLink", None)

    assert at_once(engine, graph, add, add) == [None, None]
    with Session(engine) as session:
        assert len(session.exec(select(TargetCompany)).all()) == 1


def test_companies_added_at_once_never_pass_the_limit(
    engine: Engine, graph: SkillGraph, roadmap_id: int
) -> None:
    def adding(name: str) -> Callable[[Roadmaps], str | None]:
        return lambda roadmaps: roadmaps.add_target_company(
            roadmaps.session.get_one(Roadmap, roadmap_id), name, None
        )

    with Session(engine) as session:
        roadmaps = Roadmaps(session, graph, session.get_one(Developer, 1))
        for number in range(MAX_TARGET_COMPANIES - 1):
            assert adding(f"Company {number}")(roadmaps) is None

    answers = at_once(engine, graph, adding("CareLink"), adding("Medora"))

    assert sorted(answers, key=str) == [None, TOO_MANY_COMPANIES]
    with Session(engine) as session:
        assert len(session.exec(select(TargetCompany)).all()) == MAX_TARGET_COMPANIES


def check_naming(company: str) -> MarketCheck:
    post = Post(company, "Engineer", "lever.co", None, "https://jobs.lever.co/x/1")
    group = CompanyPosts(company, (post,))
    return MarketCheck(SearchScope.ROLE_ALONE.at(None), "q", False, (post,), (group,))


def brief(domain: str | None = None, *companies: NamedCompany) -> MarketBrief:
    """What the market check was asked about, when it was asked."""
    return MarketBrief("Python backend", domain, None, 1, {}, companies)


CARELINK = NamedCompany("CareLink", "carelink")


@pytest.mark.parametrize("checked_before", [True, False])
def test_a_company_removed_while_a_market_check_is_stored_leaves_no_posts(
    engine: Engine, graph: SkillGraph, roadmap_id: int, checked_before: bool
) -> None:
    """Without an earlier check the removal finds no posts to drop: only the lock makes the
    one storing them see that the company is gone."""
    with Session(engine) as session:
        roadmaps = Roadmaps(session, graph, session.get_one(Developer, 1))
        roadmap = session.get_one(Roadmap, roadmap_id)
        roadmaps.add_target_company(roadmap, "CareLink", None)
        if checked_before:
            roadmaps.store_market(roadmap, brief(None, CARELINK), check_naming("CareLink"), TODAY)
        (company,) = roadmaps.target_companies(roadmap)
        assert company.id is not None
        company_id = company.id

    def refresh(roadmaps: Roadmaps) -> object:
        roadmap = roadmaps.session.get_one(Roadmap, roadmap_id)
        check = check_naming("CareLink")
        return roadmaps.store_market(roadmap, brief(None, CARELINK), check, TODAY).number

    def remove(roadmaps: Roadmaps) -> object:
        roadmap = roadmaps.session.get_one(Roadmap, roadmap_id)
        return roadmaps.remove_target_company(roadmap, company_id)

    at_once(engine, graph, refresh, remove)

    with Session(engine) as session:
        (snapshot,) = session.exec(select(MarketSnapshot))
        assert snapshot.company_posts == []


@pytest.mark.parametrize("view_leads", [True, False])
def test_a_ranking_stored_while_a_view_re_plans_is_kept_with_its_reasons(
    engine: Engine, graph: SkillGraph, roadmap_id: int, view_leads: bool
) -> None:
    """The view stores version 2 for a change of the profile. The ranking then plans again, from
    that version: the answer was paid for, and is never dropped for a lost race."""
    docker, git = graph.find_by_name("Docker"), graph.find_by_name("Git")
    assert docker is not None and git is not None
    with Session(engine) as session:
        roadmap = session.get_one(Roadmap, roadmap_id)
        roadmap.goal_type = GoalType.PROJECT
        rust = custom_skill_named(session, session.get_one(Developer, 1), graph, "Rust")
        session.flush()
        assert rust.id is not None
        added = GapAdjustment.add(CustomSkillRef(rust.id), Level.BEGINNER)
        session.add(StoredAdjustment.storing(roadmap_id, added))
        session.commit()

    def view(roadmaps: Roadmaps) -> None:
        roadmaps.current_path(roadmaps.session.get_one(Roadmap, roadmap_id))

    def store(roadmaps: Roadmaps) -> None:
        roadmap = roadmaps.session.get_one(Roadmap, roadmap_id)
        roadmaps.store_product_needs(roadmap, "Goal", [git.id, docker.id], TODAY)

    order = (view, store) if view_leads else (store, view)
    at_once(engine, graph, *order, in_order=True)

    with Session(engine) as session:
        (ranked,) = session.exec(select(ProductNeeds))
        assert ranked.ranked() == [git.id, docker.id]
        versions = session.exec(select(PathVersion).order_by(col(PathVersion.number))).all()
        assert [version.steps[0].skill_id for version in versions] == [docker.id, docker.id, git.id]
        reasons = {change.reason for version in versions for change in version.changes}
        assert ChangeReason.NEEDS in reasons


@pytest.mark.parametrize("change_leads", [True, False])
def test_a_target_domain_saved_while_a_market_answer_is_stored(
    engine: Engine, graph: SkillGraph, roadmap_id: int, change_leads: bool
) -> None:
    """Saved first, the answer waits for it and is dropped (#289). Saved second, it waits for
    the answer, which keeps the label of the domain that was searched."""
    with Session(engine) as session:
        roadmaps = Roadmaps(session, graph, session.get_one(Developer, 1))
        set_target_domain(roadmaps, session.get_one(Roadmap, roadmap_id), "fintech")

    def save(roadmaps: Roadmaps) -> None:
        set_target_domain(roadmaps, roadmaps.session.get_one(Roadmap, roadmap_id), "healthtech")

    def store(roadmaps: Roadmaps) -> None:
        roadmap = roadmaps.session.get_one(Roadmap, roadmap_id)
        roadmaps.store_market(roadmap, brief("fintech"), check_naming("CareLink"), TODAY)

    at_once(engine, graph, *((save, store) if change_leads else (store, save)), in_order=True)

    with Session(engine) as session:
        assert session.get_one(Roadmap, roadmap_id).target_domain == "healthtech"
        stored = [row.target_domain for row in session.exec(select(MarketSnapshot))]
        assert stored == ([] if change_leads else ["fintech"])


@pytest.mark.parametrize("change_leads", [True, False])
def test_a_company_named_again_with_another_board_while_its_posts_are_stored_has_none(
    engine: Engine, graph: SkillGraph, roadmap_id: int, change_leads: bool
) -> None:
    with Session(engine) as session:
        roadmaps = Roadmaps(session, graph, session.get_one(Developer, 1))
        roadmaps.add_target_company(session.get_one(Roadmap, roadmap_id), "CareLink", None)

    def name_again(roadmaps: Roadmaps) -> None:
        roadmap = roadmaps.session.get_one(Roadmap, roadmap_id)
        (company,) = roadmaps.target_companies(roadmap)
        assert roadmaps.remove_target_company(roadmap, company.id or 0)
        assert roadmaps.add_target_company(roadmap, "CareLink", None, "carelinkhq") is None

    def store(roadmaps: Roadmaps) -> None:
        roadmap = roadmaps.session.get_one(Roadmap, roadmap_id)
        roadmaps.store_market(roadmap, brief(None, CARELINK), check_naming("CareLink"), TODAY)

    order = (name_again, store) if change_leads else (store, name_again)
    at_once(engine, graph, *order, in_order=True)

    with Session(engine) as session:
        (company,) = session.exec(select(TargetCompany))
        (snapshot,) = session.exec(select(MarketSnapshot))
        assert (company.board, snapshot.company_posts) == ("carelinkhq", [])


@pytest.mark.parametrize("change_leads", [True, False])
def test_a_description_changed_while_a_ranking_is_stored(
    engine: Engine, graph: SkillGraph, roadmap_id: int, change_leads: bool
) -> None:
    """Changed first, the ranking waits for it and is dropped (#289). Changed second, the
    ranking names the description it was made for."""
    git = graph.find_by_name("Git")
    assert git is not None
    with Session(engine) as session:
        roadmap = session.get_one(Roadmap, roadmap_id)
        roadmap.goal_type = GoalType.PROJECT
        session.add(roadmap)
        session.commit()

    def describe(roadmaps: Roadmaps) -> None:
        roadmap = roadmaps.session.get_one(Roadmap, roadmap_id)
        set_project_description(roadmaps, roadmap, "A shop")

    def store(roadmaps: Roadmaps) -> None:
        roadmap = roadmaps.session.get_one(Roadmap, roadmap_id)
        roadmaps.store_product_needs(roadmap, "Goal", [git.id], TODAY)

    order = (describe, store) if change_leads else (store, describe)
    at_once(engine, graph, *order, in_order=True)

    with Session(engine) as session:
        assert session.get_one(Roadmap, roadmap_id).description == "A shop"
        stored = [row.description for row in session.exec(select(ProductNeeds))]
        assert stored == ([] if change_leads else ["Goal"])


def test_the_same_new_custom_skill_stored_twice_at_once_is_one_row(
    engine: Engine, graph: SkillGraph, roadmap_id: int
) -> None:
    def store(roadmaps: Roadmaps) -> int | None:
        skill_id = custom_skill_named(roadmaps.session, roadmaps.developer, graph, "Rust").id
        roadmaps.session.commit()
        return skill_id

    first, second = at_once(engine, graph, store, store)

    assert first == second
    with Session(engine) as session:
        assert len(session.exec(select(CustomSkill).where(CustomSkill.name == "Rust")).all()) == 1


def test_a_missing_baseline_skill_made_by_two_views_at_once_is_one_row(
    engine: Engine, graph: SkillGraph, roadmap_id: int
) -> None:
    with Session(engine) as session:
        session.exec(delete(Step))
        session.exec(delete(PathVersion))
        session.exec(delete(CustomSkill))
        session.commit()

    def view(roadmaps: Roadmaps) -> int:
        return roadmaps.current_path(roadmaps.session.get_one(Roadmap, roadmap_id)).number

    assert at_once(engine, graph, view, view) == [1, 1]
    with Session(engine) as session:
        assert len(session.exec(select(CustomSkill)).all()) == 1


@pytest.mark.parametrize("ranking", [False, True])
def test_a_missing_baseline_skill_is_no_deadlock_between_a_view_and_a_gap_change(
    engine: Engine, graph: SkillGraph, roadmap_id: int, ranking: bool
) -> None:
    """Both need the baseline row and the roadmap: they must take them in the same order.
    So does the claim of a product needs ranking (#261), whose row refers to the roadmap."""
    git = graph.find_by_name("Git")
    assert git is not None
    with Session(engine) as session:
        session.exec(delete(Step))
        session.exec(delete(PathVersion))
        session.exec(delete(CustomSkill))
        session.exec(update(Roadmap).values(goal_type=GoalType.PROJECT))
        session.commit()

    def view(roadmaps: Roadmaps) -> object:
        roadmap = roadmaps.session.get_one(Roadmap, roadmap_id)
        if not ranking:
            return roadmaps.current_path(roadmap).number
        brief = roadmaps.needs_brief(roadmap)
        assert brief is not None
        lease, now = roadmaps.limits.enrichment_lease, datetime.now(UTC)
        return type(claim_check(roadmaps.session, roadmap_id, brief, now, lease))

    def change(roadmaps: Roadmaps) -> object:
        adjustment = GapAdjustment.exclude(git.id)
        return roadmaps.add_adjustment(roadmaps.session.get_one(Roadmap, roadmap_id), adjustment)

    with first_writes_together(engine, pause_between_writes=0.3), ThreadPoolExecutor(2) as pool:
        answers = list(pool.map(partial(in_session, engine, graph), (view, change)))

    assert answers == [Claimed if ranking else 1, None]


def test_a_custom_skill_whose_id_is_taken_is_an_error_not_a_silent_skip(
    engine: Engine, graph: SkillGraph, roadmap_id: int
) -> None:
    """A sequence left behind the rows (a careless copy of data) must not go unseen."""
    with Session(engine) as session:
        taken = session.exec(select(CustomSkill.id)).one()  # the baseline skill's
        restart = text(f"ALTER SEQUENCE custom_skills_id_seq RESTART WITH {taken}")
        session.connection().execute(restart)

        with pytest.raises(RuntimeError, match="sequence"):
            custom_skill_named(session, session.get_one(Developer, 1), graph, "Rust")


def test_the_same_domain_added_twice_at_once_is_one_row(
    engine: Engine, graph: SkillGraph, roadmap_id: int
) -> None:
    def adding(name: str, years: int) -> Callable[[Roadmaps], bool]:
        return lambda roadmaps: store_domain(roadmaps, name, years)

    answers = at_once(engine, graph, adding("fintech", 1), adding("FinTech", 5))

    assert sorted(answers) == [False, True]  # one added it, the other changed its years
    with Session(engine) as session:
        (stored,) = session.exec(select(DomainExperience))
        assert stored.years == (5 if answers[0] else 1)


def test_a_domain_changed_while_it_is_removed_is_no_error(
    engine: Engine, graph: SkillGraph, roadmap_id: int
) -> None:
    with Session(engine) as session:
        roadmaps = Roadmaps(session, graph, session.get_one(Developer, 1))
        store_domain(roadmaps, "fintech", 1)
        (row,) = domain_rows(roadmaps)
        row_id = row.id or 0

    def remove(roadmaps: Roadmaps) -> None:
        experience = find_domain(roadmaps, row_id)
        assert experience is not None
        remove_domain_experience(roadmaps, experience)

    at_once(engine, graph, lambda roadmaps: store_domain(roadmaps, "fintech", 5), remove)

    with Session(engine) as session:
        assert [row.years for row in session.exec(select(DomainExperience))] in ([], [5])


def planned_goal(roadmaps: Roadmaps, *custom_skills: str) -> Roadmap:
    """A free-text goal the AI planned, naming these new custom skills."""
    targets = [GoalTarget(name, Level.BEGINNER, 1) for name in custom_skills]
    answers = RoadmapAnswers.model_validate(
        {"hours_per_week": 5, "target_date": None, "preferred_format": "video"},
        context={"today": TODAY},
    )
    goal = FreeTextGoal(" and ".join(custom_skills), GoalType.PROJECT, answers)
    roadmap = new_free_text_roadmap(roadmaps, goal, AIResult(GoalPlan(tuple(targets))))
    assert roadmap is not None
    return roadmap


def test_two_free_text_goals_at_once_are_both_made_and_one_is_active(
    engine: Engine, graph: SkillGraph, roadmap_id: int
) -> None:
    """One developer's two goals name the same new custom skills in opposite orders, which must
    not deadlock."""

    def opening(*names: str) -> Callable[[Roadmaps], int | None]:
        def request(roadmaps: Roadmaps) -> int | None:
            roadmap = planned_goal(roadmaps, *names)
            roadmaps.activate(roadmap)
            return roadmap.id

        return request

    made = at_once(engine, graph, opening("Rust", "Elixir"), opening("Elixir", "Rust"))

    with Session(engine) as session:
        assert len(session.exec(select(Roadmap)).all()) == 3
        (active,) = session.exec(select(Roadmap.id).where(col(Roadmap.is_active)))
        assert active in made
        names = [skill.name for skill in session.exec(select(CustomSkill))]
        assert (names.count("Rust"), names.count("Elixir")) == (1, 1)


def test_of_one_goal_template_chosen_twice_at_once_the_second_clashes(
    engine: Engine, graph: SkillGraph, roadmap_id: int
) -> None:
    """The routes answer the clash by reopening the roadmap that was made first."""
    template = load_goal_templates(PROJECT_ROOT / "app/data/goal_templates.json", graph)[
        "python-backend"
    ]

    def choose(roadmaps: Roadmaps) -> str:
        answers = RoadmapAnswers.model_validate(
            {"hours_per_week": 5, "target_date": None, "preferred_format": "video"},
            context={"today": TODAY},
        )
        try:
            roadmaps.activate(new_template_roadmap(roadmaps.developer, template, answers))
        except IntegrityError:
            roadmaps.session.rollback()
            earlier = template_roadmap(roadmaps.session, roadmaps.developer, template.id)
            assert earlier is not None
            assert earlier.is_active
            return "clash"
        return "made"

    assert sorted(at_once(engine, graph, choose, choose)) == ["clash", "made"]


def confirming(graph: SkillGraph, *names: str) -> Callable[[Roadmaps], list[Outcome]]:
    """Confirm skills from GitHub, in this order: graph skills or new custom ones."""
    rating = SkillRating(level=Level.BEGINNER, years=1)

    def confirmation(name: str) -> Confirmation:
        skill = graph.find_by_name(name)
        return Confirmation(rating, skill.id) if skill else Confirmation(rating, None, name)

    chosen = [confirmation(name) for name in names]
    return lambda roadmaps: [outcome for outcome, _ in confirm_skills(roadmaps, chosen)]


@pytest.mark.parametrize("names", [("Rust", "Elixir"), ("Python", "Docker"), ("Docker", "Rust")])
def test_two_imports_at_once_in_opposite_orders_do_not_wait_for_each_other(
    engine: Engine, graph: SkillGraph, roadmap_id: int, names: tuple[str, str]
) -> None:
    with Session(engine) as session:  # another developer: the two share no row
        session.add(Developer(display_name="Eve", email="eve@example.com"))
        session.commit()

    def run(developer_id: int, order: tuple[str, ...]) -> list[Outcome] | str:
        with Session(engine) as session:
            roadmaps = Roadmaps(session, graph, session.get_one(Developer, developer_id))
            try:
                return confirming(graph, *order)(roadmaps)
            except ProfileChanged:
                return "changed"

    for developers in ((1, 2), (1, 1)):
        with (
            first_writes_together(engine, pause_between_writes=0.1),
            ThreadPoolExecutor(2) as pool,
        ):
            answers = list(pool.map(run, developers, (names, names[::-1])))
        added = [Outcome.ADDED, Outcome.ADDED]
        assert answers == [added, added] or (developers == (1, 1) and "changed" in answers)
        with Session(engine) as session:
            session.exec(delete(ProfileSkill))
            session.exec(delete(CustomSkill).where(col(CustomSkill.name).in_(["Rust", "Elixir"])))
            session.commit()


def test_a_step_reviewed_done_twice_at_once_is_completed_once_and_keeps_both_attempts(
    engine: Engine, graph: SkillGraph, roadmap_id: int
) -> None:
    """One review at a time is claimed, so the second one runs only once the first one's claim is
    over: both then store what was paid for."""
    evidence = Evidence(text="I committed, branched and merged a small project.")
    done = AIResult(EvidenceReview(Review(Verdict.DONE), link_read=None))

    def submit(roadmaps: Roadmaps) -> Refusal | None:
        roadmap = roadmaps.session.get_one(Roadmap, roadmap_id)
        version = roadmaps.version(roadmap, 1)
        assert version is not None
        step = version.steps[0]
        checkpoint = Checkpoint("Git", step.checkpoint, step.target_level)
        pending = PendingReview(roadmap, step, Claimed(evidence, uuid4()), checkpoint)
        return store_review(roadmaps, pending, done)

    assert sorted(at_once(engine, graph, submit, submit), key=str) == [None, Refusal.ALREADY_DONE]
    assert version_numbers(engine, roadmap_id) == [1, 2]
    with Session(engine) as session:
        assert len(session.exec(select(EvidenceSubmission)).all()) == 2


def claiming(roadmap_id: int, number: int) -> Callable[[Roadmaps], int | None]:
    """Claim the enrichment of path version `number`."""

    def request(roadmaps: Roadmaps) -> int | None:
        version = roadmaps.version(roadmaps.session.get_one(Roadmap, roadmap_id), number)
        assert version is not None
        return roadmaps.claim_enrichment(version)

    return request


def add_version_2(engine: Engine, roadmap_id: int) -> None:
    with Session(engine) as session:
        session.add(PathVersion(roadmap_id=roadmap_id, number=2))
        session.commit()


def test_of_two_versions_claimed_at_once_only_the_later_one_is_enriched(
    engine: Engine, graph: SkillGraph, roadmap_id: int
) -> None:
    add_version_2(engine, roadmap_id)

    claims = at_once(engine, graph, claiming(roadmap_id, 2), claiming(roadmap_id, 1), in_order=True)

    assert claims == [1, None]


def test_a_version_made_while_an_earlier_one_is_being_claimed_waits_and_is_refused(
    engine: Engine, graph: SkillGraph, roadmap_id: int
) -> None:
    committing, go_on = threading.Event(), threading.Event()

    def hold(_: object) -> None:
        committing.set()
        assert go_on.wait(5)

    def claim(number: int) -> int | None:
        with Session(engine) as session:
            roadmaps = Roadmaps(session, graph, session.get_one(Developer, 1))
            if number == 1:
                event.listen(session, "before_commit", hold)
            return claiming(roadmap_id, number)(roadmaps)

    with ThreadPoolExecutor(2) as pool:
        first = pool.submit(claim, 1)
        assert committing.wait(5)  # its claim is written, not committed
        add_version_2(engine, roadmap_id)  # a re-plan does not wait for it
        second = pool.submit(claim, 2)
        wait([second], timeout=0.3)
        waited = not second.done()
        go_on.set()

        assert (waited, first.result(5), second.result(5)) == (True, 1, None)


def test_a_write_gives_up_on_a_lock_when_its_wait_is_over(engine: Engine, roadmap_id: int) -> None:
    change = update(Roadmap).where(col(Roadmap.id) == roadmap_id).values(goal_text="x")
    with engine.begin() as holder:
        holder.execute(change)
        with (
            pytest.raises(OperationalError, match="lock"),
            another_connection(engine).begin() as other,
        ):
            other.execute(change)


def test_a_nul_character_is_refused_not_an_error(client: TestClient) -> None:
    form = {"display_name": "Ada\x00", "email": "ada@example.com"}

    assert client.post("/developers", data=form).status_code == 422


def test_the_json_api_answers_a_nul_character_as_a_problem(client: TestClient) -> None:
    create_developer(client)
    skill = {"name": "Ru\x00st", "level": "Beginner", "years": 1}

    response = client.post("/api/v1/profile/custom-skills", json=skill)

    assert response.status_code == 422
    assert response.json()["type"] == "urn:waystack:problem:invalid-request"
