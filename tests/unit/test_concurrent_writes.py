"""Two requests write to the same roadmap at once (#258). SQLite runs one writer at a time; on
Postgres both transactions are open together, so these run there (`make test-postgres`)."""

from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from datetime import date

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine, text, update
from sqlalchemy.exc import OperationalError
from sqlmodel import Session, col, create_engine, select

from app.config import PROJECT_ROOT
from app.db import connect_args, insert_into, migrate_to_head
from app.domain.market import CompanyPosts, MarketCheck, Post, SearchScope
from app.domain.path import StepStatus
from app.domain.profile import GoalType, Level
from app.domain.skill_graph import SkillGraph, load_skill_graph
from app.domain.target_companies import MAX_TARGET_COMPANIES, TOO_MANY_COMPANIES
from app.models import (
    CustomSkill,
    Developer,
    DomainExperience,
    MarketSnapshot,
    PathVersion,
    ProfileSkill,
    Roadmap,
    RoadmapTarget,
    TargetCompany,
)
from app.roadmaps import Refusal, Roadmaps
from app.skill_profile import custom_skill_named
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


def at_once[T](engine: Engine, graph: SkillGraph, *requests: Callable[[Roadmaps], T]) -> list[T]:
    """Each request in a thread and session of its own, as the app runs them; all have read
    before any writes. An error in one fails the test."""

    def run(request: Callable[[Roadmaps], T]) -> T:
        with Session(engine) as session:
            return request(Roadmaps(session, graph, session.get_one(Developer, 1)))

    with (
        first_writes_together(engine, len(requests)),
        ThreadPoolExecutor(max_workers=len(requests)) as pool,
    ):
        return list(pool.map(run, requests))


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


def test_of_two_enrichments_claimed_at_once_one_stores(
    engine: Engine, graph: SkillGraph, roadmap_id: int
) -> None:
    """The conditional update of `app/api/enrichment.py`."""

    def claim(roadmaps: Roadmaps) -> int:
        claimed = roadmaps.session.exec(
            update(PathVersion)
            .where(
                col(PathVersion.roadmap_id) == roadmap_id,
                col(PathVersion.enrichment_attempts) == 0,
            )
            .values(enrichment_attempts=1)
        )
        roadmaps.session.commit()
        return claimed.rowcount

    assert sorted(at_once(engine, graph, claim, claim)) == [0, 1]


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
            roadmaps.store_market(roadmap, check_naming("CareLink"), TODAY)
        (company,) = roadmaps.target_companies(roadmap)
        assert company.id is not None
        company_id = company.id

    def refresh(roadmaps: Roadmaps) -> object:
        roadmap = roadmaps.session.get_one(Roadmap, roadmap_id)
        return roadmaps.store_market(roadmap, check_naming("CareLink"), TODAY).number

    def remove(roadmaps: Roadmaps) -> object:
        roadmap = roadmaps.session.get_one(Roadmap, roadmap_id)
        return roadmaps.remove_target_company(roadmap, company_id)

    at_once(engine, graph, refresh, remove)

    with Session(engine) as session:
        (snapshot,) = session.exec(select(MarketSnapshot))
        assert snapshot.company_posts == []


def test_the_same_new_custom_skill_stored_twice_at_once_is_one_row(
    engine: Engine, graph: SkillGraph, roadmap_id: int
) -> None:
    def store(roadmaps: Roadmaps) -> int | None:
        skill_id = custom_skill_named(roadmaps.session, graph, "Rust").id
        roadmaps.session.commit()
        return skill_id

    first, second = at_once(engine, graph, store, store)

    assert first == second
    with Session(engine) as session:
        assert len(session.exec(select(CustomSkill).where(CustomSkill.name == "Rust")).all()) == 1


def test_a_custom_skill_whose_id_is_taken_is_an_error_not_a_silent_skip(
    engine: Engine, graph: SkillGraph
) -> None:
    """A sequence left behind the rows (a careless copy of data) must not go unseen."""
    with Session(engine) as session:
        session.connection().execute(text("ALTER SEQUENCE custom_skills_id_seq RESTART WITH 1"))

        with pytest.raises(RuntimeError, match="sequence"):
            custom_skill_named(session, graph, "Rust")


def test_the_same_domain_stored_twice_at_once_is_one_row(
    engine: Engine, graph: SkillGraph, roadmap_id: int
) -> None:
    def storing(years: int) -> Callable[[Roadmaps], None]:
        def request(roadmaps: Roadmaps) -> None:
            key = [col(DomainExperience.developer_id), col(DomainExperience.domain_key)]
            roadmaps.session.exec(
                insert_into(roadmaps.session, DomainExperience)
                .values(developer_id=1, domain="fintech", domain_key="fintech", years=years)
                .on_conflict_do_update(index_elements=key, set_={"years": years})
            )
            roadmaps.session.commit()

        return request

    at_once(engine, graph, storing(1), storing(5))

    with Session(engine) as session:
        (stored,) = session.exec(select(DomainExperience))
        assert stored.years in (1, 5)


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
