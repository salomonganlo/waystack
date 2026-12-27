"""The roadmap module's interface, against a real database session: planning, completion and
activation as one developer's `Roadmaps` sees them (D5, D15)."""

from collections.abc import Iterator, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import date
from threading import Barrier

import pytest
from sqlalchemy import Engine, delete, event
from sqlmodel import Session, create_engine, select

from app.agent.market import MarketBrief
from app.config import PROJECT_ROOT
from app.db import connect_args, migrate_to_head
from app.domain import gap
from app.domain.enrichment import TextSource, WrittenText
from app.domain.gap import BASELINE_SKILL_NAME, CustomSkillRef
from app.domain.limits import Limits
from app.domain.market import MarketCheck, Post, SearchScope
from app.domain.path import StepStatus
from app.domain.profile import GoalType, Level
from app.domain.skill_graph import SkillGraph, load_skill_graph
from app.models import (
    CustomSkill,
    Developer,
    GapAdjustment,
    MarketSnapshot,
    PathVersion,
    ProfileSkill,
    Roadmap,
    RoadmapTarget,
    Step,
)
from app.roadmaps import Refusal, Roadmaps
from app.skill_profile import custom_skill_named
from tests.databases import first_writes_together


@pytest.fixture(scope="session")
def graph() -> SkillGraph:
    return load_skill_graph(PROJECT_ROOT / "skills.json")


@pytest.fixture
def engine(database_url: str) -> Iterator[Engine]:
    engine = create_engine(database_url, connect_args=connect_args(database_url, 5))
    migrate_to_head(engine)
    yield engine
    engine.dispose()


@pytest.fixture
def session(engine: Engine) -> Iterator[Session]:
    with Session(engine) as session:
        yield session


def skill_id(graph: SkillGraph, name: str) -> int:
    skill = graph.find_by_name(name)
    assert skill is not None, name
    return skill.id


def developer_named(session: Session, email: str = "dev@example.com") -> Developer:
    developer = Developer(display_name="Dev", email=email)
    session.add(developer)
    session.commit()
    return developer


def roadmap_for(
    session: Session, graph: SkillGraph, developer: Developer, *names: str, active: bool = True
) -> Roadmap:
    """A stored roadmap whose targets are `names` at Beginner, not yet planned."""
    assert developer.id is not None
    roadmap = Roadmap(
        developer_id=developer.id,
        goal_type=GoalType.ROLE,
        goal_text="Goal",
        is_active=active,
        targets=[
            RoadmapTarget(skill_id=skill_id(graph, name), level=Level.BEGINNER, priority=1)
            for name in names
        ],
    )
    session.add(roadmap)
    session.commit()
    return roadmap


def test_the_first_view_plans_version_1_with_a_step_per_gap_item(
    session: Session, graph: SkillGraph
) -> None:
    developer = developer_named(session)
    roadmap = roadmap_for(session, graph, developer, "Git", "Docker")
    roadmaps = Roadmaps(session, graph, developer)

    version = roadmaps.current_path(roadmap)

    assert version.number == 1
    assert {step.skill for step in version.steps} >= {skill_id(graph, "Git")}
    assert roadmaps.latest_version(roadmap) == version
    assert roadmaps.current_path(roadmap).id == version.id  # nothing changed: no new version


def first_step(version_steps: Sequence[Step]) -> Step:
    return min(version_steps, key=lambda step: step.position)


def planned(session: Session, graph: SkillGraph, *names: str) -> tuple[Roadmaps, Roadmap]:
    developer = developer_named(session)
    roadmap = roadmap_for(session, graph, developer, *names)
    roadmaps = Roadmaps(session, graph, developer)
    roadmaps.current_path(roadmap)
    return roadmaps, roadmap


def test_completing_a_step_raises_the_level_and_stores_the_next_version(
    session: Session, graph: SkillGraph
) -> None:
    roadmaps, roadmap = planned(session, graph, "Git", "Docker")
    version_1 = roadmaps.latest_version(roadmap)
    assert version_1 is not None
    step = first_step(version_1.steps)

    refusal = roadmaps.complete(step, StepStatus.DONE_SELF_REPORTED)

    assert refusal is None
    latest = roadmaps.latest_version(roadmap)
    assert latest is not None and latest.number == 2
    assert [s.status for s in latest.steps if s.skill == step.skill] == [
        StepStatus.DONE_SELF_REPORTED
    ]
    assert roadmaps.profile_levels()[step.skill] == step.target_level


def exclude(session: Session, roadmaps: Roadmaps, roadmap: Roadmap, graph: SkillGraph, name: str):
    """A gap change re-planned into the next version: `name` leaves the gap."""
    assert roadmap.id is not None
    session.add(GapAdjustment.storing(roadmap.id, gap.GapAdjustment.exclude(skill_id(graph, name))))
    session.commit()
    return roadmaps.current_path(roadmap)


def test_a_done_step_cannot_be_completed_again(session: Session, graph: SkillGraph) -> None:
    roadmaps, roadmap = planned(session, graph, "Git", "Docker")
    version_1 = roadmaps.latest_version(roadmap)
    assert version_1 is not None
    step = first_step(version_1.steps)
    assert roadmaps.can_complete(step) is None
    roadmaps.complete(step, StepStatus.DONE_SELF_REPORTED)
    latest = roadmaps.latest_version(roadmap)
    assert latest is not None
    done = next(s for s in latest.steps if s.skill == step.skill)

    assert roadmaps.can_complete(done) is Refusal.ALREADY_DONE
    assert roadmaps.complete(step, StepStatus.DONE_SELF_REPORTED) is Refusal.ALREADY_DONE


def test_a_step_of_an_earlier_version_is_stale(session: Session, graph: SkillGraph) -> None:
    roadmaps, roadmap = planned(session, graph, "Git", "Docker")
    version_1 = roadmaps.latest_version(roadmap)
    assert version_1 is not None
    docker = next(s for s in version_1.steps if s.skill == skill_id(graph, "Docker"))
    exclude(session, roadmaps, roadmap, graph, "Git")

    assert roadmaps.can_complete(docker) is Refusal.STALE_STEP
    assert roadmaps.complete(docker, StepStatus.DONE_SELF_REPORTED) is Refusal.STALE_STEP
    assert skill_id(graph, "Docker") not in roadmaps.profile_levels()


def test_a_lost_race_is_stale_and_leaves_the_profile_unchanged(
    engine: Engine, session: Session, graph: SkillGraph
) -> None:
    roadmaps, roadmap = planned(session, graph, "Git", "Docker")
    version_1 = roadmaps.latest_version(roadmap)
    assert version_1 is not None
    docker = next(s for s in version_1.steps if s.skill == skill_id(graph, "Docker"))

    def other_request(*_: object) -> None:  # Git leaves the gap first: version 2 is stored
        with Session(engine) as other:
            theirs = Roadmaps(other, graph, other.get_one(Developer, roadmap.developer_id))
            exclude(other, theirs, other.get_one(Roadmap, roadmap.id), graph, "Git")

    event.listen(Session, "before_flush", other_request, once=True)
    try:
        refusal = roadmaps.complete(docker, StepStatus.DONE_SELF_REPORTED)
    finally:
        event.remove(Session, "before_flush", other_request)

    assert refusal is Refusal.STALE_STEP
    assert roadmaps.profile_levels() == {}
    latest = roadmaps.latest_version(roadmap)
    assert latest is not None and latest.number == 2
    assert all(not step.is_done for step in latest.steps)


def test_current_path_uses_the_winners_version_when_another_request_stored_first(
    engine: Engine, session: Session, graph: SkillGraph, monkeypatch: pytest.MonkeyPatch
) -> None:
    roadmaps, roadmap = planned(session, graph, "Git", "Docker")
    git, docker = skill_id(graph, "Git"), skill_id(graph, "Docker")
    current = roadmaps.gap(roadmap)
    ours = replace(  # our view saw Git leave the gap: it would store version 2 without Git
        current,
        items=tuple(item for item in current.items if item.skill != git),
        excluded=(git,),
    )
    monkeypatch.setattr(roadmaps, "gap", lambda _: ours)

    def other_request(*_: object) -> None:  # Docker leaves first: their version 2 wins
        with Session(engine) as other:
            theirs = Roadmaps(other, graph, other.get_one(Developer, roadmap.developer_id))
            exclude(other, theirs, other.get_one(Roadmap, roadmap.id), graph, "Docker")

    event.listen(Session, "before_flush", other_request, once=True)
    try:
        version = roadmaps.current_path(roadmap)
    finally:
        event.remove(Session, "before_flush", other_request)

    skills = {step.skill for step in version.steps}
    assert version.number == 2
    assert git in skills
    assert docker not in skills


def test_activating_a_roadmap_leaves_exactly_one_active(
    session: Session, graph: SkillGraph
) -> None:
    developer = developer_named(session)
    other = developer_named(session, "other@example.com")
    first = roadmap_for(session, graph, developer, "Git")
    second = roadmap_for(session, graph, developer, "Docker", active=False)
    theirs = roadmap_for(session, graph, other, "Git")
    roadmaps = Roadmaps(session, graph, developer)

    roadmaps.activate(second)

    session.expire_all()
    assert [r.is_active for r in (first, second)] == [False, True]
    assert theirs.is_active  # another developer's roadmap is not touched
    assert roadmaps.active() == second


def test_activating_a_new_roadmap_stores_it_as_the_active_one(
    session: Session, graph: SkillGraph
) -> None:
    developer = developer_named(session)
    first = roadmap_for(session, graph, developer, "Git")
    assert developer.id is not None
    new = Roadmap(
        developer_id=developer.id, goal_type=GoalType.ROLE, goal_text="New", is_active=False
    )
    roadmaps = Roadmaps(session, graph, developer)

    roadmaps.activate(new)

    session.expire_all()
    assert new.id is not None and not first.is_active
    assert roadmaps.active() == new


def test_replanning_the_active_roadmap_leaves_the_others_for_their_next_view(
    session: Session, graph: SkillGraph
) -> None:
    developer = developer_named(session)
    assert developer.id is not None
    active = roadmap_for(session, graph, developer, "Git", "Docker")
    other = roadmap_for(session, graph, developer, "Git", "Docker", active=False)
    roadmaps = Roadmaps(session, graph, developer)
    for roadmap in (active, other):
        roadmaps.current_path(roadmap)
    session.add(
        ProfileSkill(
            developer_id=developer.id,
            skill_id=skill_id(graph, "Git"),
            level=Level.BEGINNER,
            years=1,
        )
    )
    session.commit()

    roadmaps.replan_active()

    numbers = []
    for roadmap in (active, other):
        latest = roadmaps.latest_version(roadmap)
        assert latest is not None
        numbers.append(latest.number)
    assert numbers == [2, 1]
    assert roadmaps.current_path(other).number == 2  # re-planned on its next view


@pytest.mark.parametrize("pending", ["new", "dirty"])
@pytest.mark.parametrize("write", ["complete", "activate", "replan_active", "current_path"])
def test_a_write_method_refuses_a_session_with_pending_changes(
    session: Session, graph: SkillGraph, write: str, pending: str
) -> None:
    roadmaps, roadmap = planned(session, graph, "Git", "Docker")
    version = roadmaps.latest_version(roadmap)
    assert version is not None
    step = version.steps[0]  # loaded now: a later load would flush the pending change
    calls = {
        "complete": lambda: roadmaps.complete(step, StepStatus.DONE_SELF_REPORTED),
        "activate": lambda: roadmaps.activate(roadmap),
        "replan_active": roadmaps.replan_active,
        "current_path": lambda: roadmaps.current_path(roadmap),
    }
    if pending == "new":
        assert roadmap.id is not None
        session.add(GapAdjustment.storing(roadmap.id, gap.GapAdjustment.exclude(1)))
    else:
        roadmap.goal_text = "changed but not committed"

    with pytest.raises(AssertionError, match="pending"):
        calls[write]()

    session.rollback()
    assert session.get_one(Roadmap, roadmap.id).goal_text == "Goal"


def test_the_labeller_names_graph_skills_by_path_and_custom_skills_by_name(
    session: Session, graph: SkillGraph
) -> None:
    developer = developer_named(session)
    assert developer.id is not None
    rust = CustomSkill(developer_id=developer.id, name="Rust", name_key="rust")
    session.add(rust)
    session.commit()
    assert rust.id is not None
    git = skill_id(graph, "Git")
    roadmaps = Roadmaps(session, graph, developer)

    label = roadmaps.labeller([git, CustomSkillRef(rust.id)])

    assert label(git) == graph.path_label(git)
    assert label(CustomSkillRef(rust.id)) == "Rust"


def test_every_look_up_by_name_or_id_reads_only_the_developers_own_custom_skills(
    session: Session, graph: SkillGraph
) -> None:
    ada, bo = developer_named(session), developer_named(session, "bo@example.com")
    theirs = custom_skill_named(session, ada, graph, "RUST")
    session.commit()

    roadmaps = Roadmaps(session, graph, bo)

    names = {k: v for k, v in roadmaps.skill_names().items() if isinstance(k, CustomSkillRef)}
    assert list(names.values()) == [BASELINE_SKILL_NAME]
    assert theirs.id is not None
    with pytest.raises(KeyError):
        roadmaps.labeller([CustomSkillRef(theirs.id)])(CustomSkillRef(theirs.id))
    mine = custom_skill_named(session, bo, graph, "Rust")
    assert (mine.name, mine.id != theirs.id) == ("Rust", True)
    assert custom_skill_named(session, ada, graph, "rust").name == "RUST"


def test_a_developer_without_the_baseline_skill_gets_it_with_their_next_path(
    session: Session, graph: SkillGraph
) -> None:
    """The insert event misses a developer who was stored with plain SQL."""
    developer = developer_named(session)
    session.exec(delete(CustomSkill))
    session.commit()
    roadmap = roadmap_for(session, graph, developer, "Git")

    Roadmaps(session, graph, developer).current_path(roadmap)
    session.rollback()  # it was committed with the path

    (baseline,) = session.exec(select(CustomSkill))
    assert (baseline.developer_id, baseline.name) == (developer.id, BASELINE_SKILL_NAME)


def test_a_profile_row_never_reads_another_developers_custom_skill(
    session: Session, graph: SkillGraph
) -> None:
    """Only a damaged database has such a row: the skill it names must not show."""
    ada, bo = developer_named(session), developer_named(session, "bo@example.com")
    theirs = custom_skill_named(session, ada, graph, "RUST")
    assert bo.id is not None
    row = ProfileSkill(developer_id=bo.id, custom_skill_id=theirs.id, level=Level.BEGINNER, years=1)
    session.add(row)
    session.commit()

    assert row.custom_skill is None


def a_brief(target_domain: str | None = None) -> MarketBrief:
    return MarketBrief("Python backend", target_domain, None, 20, {})


def a_check(query: str, *companies: str) -> MarketCheck:
    posts = tuple(
        Post(company, "Backend Engineer", "lever.co", None, f"https://jobs.lever.co/{company}/1")
        for company in companies
    )
    return MarketCheck(SearchScope.ROLE_ALONE.at(None), query, False, posts)


def snapshot_rows(session: Session) -> list[MarketSnapshot]:
    session.expire_all()
    return list(session.exec(select(MarketSnapshot)))


def test_a_refresh_that_loses_a_race_with_another_refresh_still_stores_without_an_error(
    engine: Engine, session: Session, graph: SkillGraph, monkeypatch: pytest.MonkeyPatch
) -> None:
    roadmaps, roadmap = planned(session, graph, "Git", "Docker")
    roadmaps.store_market(roadmap, a_brief(), a_check("first", "ana"), date(2026, 12, 7))
    with Session(engine) as other_session:
        other = Roadmaps(other_session, graph, roadmaps.developer)
        other_roadmap = other_session.get_one(Roadmap, roadmap.id)
        read_snapshot = roadmaps.market_snapshot
        raced = False

        def read_then_race(target: Roadmap) -> MarketSnapshot | None:
            nonlocal raced
            snapshot = read_snapshot(target)  # both refreshes have read the same snapshot
            if not raced:
                raced = True
                other.store_market(
                    other_roadmap, a_brief(), a_check("second", "ben"), date(2026, 12, 8)
                )
            return snapshot

        monkeypatch.setattr(roadmaps, "market_snapshot", read_then_race)

        roadmaps.store_market(roadmap, a_brief(), a_check("third", "cy"), date(2026, 12, 9))

    (stored,) = snapshot_rows(session)  # one row per roadmap: the last store wins
    assert stored.query == "third"


@pytest.mark.parametrize("question", ["market", "product needs"])
def test_an_answer_is_dropped_when_the_question_changes_right_before_it_is_stored(
    engine: Engine, session: Session, graph: SkillGraph, question: str
) -> None:
    """The last moment another request can change it: the write has not begun (#289)."""
    roadmaps, roadmap = planned(session, graph, "Git", "Docker")
    roadmaps.store_market(roadmap, a_brief(), a_check("first", "ana"), date(2026, 12, 7))
    roadmap_id, path = roadmap.id, roadmaps.current_path(roadmap).number
    changed = False

    def change_first(_conn: object, _cursor: object, statement: str, *_: object) -> None:
        nonlocal changed
        # On Postgres the lock comes first: after it, the change would wait for this thread.
        begins = statement.startswith("INSERT INTO") or statement.endswith("FOR NO KEY UPDATE")
        if begins and not changed:
            changed = True
            with Session(engine) as other:
                stored = other.get_one(Roadmap, roadmap_id)
                stored.target_domain = "healthtech"
                stored.project_description = "A shop"
                other.add(stored)
                other.commit()

    event.listen(engine, "before_cursor_execute", change_first)
    if question == "market":
        roadmaps.store_market(roadmap, a_brief(), a_check("late", "ben"), date(2026, 12, 8))
    else:
        roadmaps.store_product_needs(
            roadmap, "Goal", [skill_id(graph, "Docker")], date(2026, 12, 8)
        )
    event.remove(engine, "before_cursor_execute", change_first)

    assert changed
    assert [row.query for row in snapshot_rows(session)] == ["first"]
    assert roadmaps.product_needs(roadmap) is None
    assert roadmaps.current_path(roadmap).number == path


def test_storing_an_answer_locks_the_roadmap_before_it_writes(
    engine: Engine, session: Session, graph: SkillGraph, monkeypatch: pytest.MonkeyPatch
) -> None:
    """On Postgres only the lock keeps a change of the roadmap out until the commit; SQLite
    leaves the clause out, so the order of the two is what a test here can show."""
    roadmaps, roadmap = planned(session, graph, "Git", "Docker")
    order: list[str] = []
    monkeypatch.setattr(roadmaps, "_lock", lambda table, row_id: order.append(table.__name__))

    def writes(_conn: object, _cursor: object, statement: str, *_: object) -> None:
        if statement.startswith("INSERT INTO"):
            order.append("insert")

    event.listen(engine, "before_cursor_execute", writes)
    roadmaps.store_market(roadmap, a_brief(), a_check("q", "ana"), date(2026, 12, 7))

    assert order[:2] == ["Roadmap", "insert"]


def test_a_snapshot_keeps_nice_to_have_skills_and_candidates_of_each_post(
    session: Session, graph: SkillGraph
) -> None:
    roadmaps, roadmap = planned(session, graph, "Git", "Docker")
    post = Post(
        "ana",
        "Backend Engineer",
        "lever.co",
        None,
        "https://jobs.lever.co/ana/1",
        skills=frozenset({1}),
        nice=frozenset({CustomSkillRef(3)}),
        candidates=("Zig",),
        nice_candidates=("Odin",),
    )
    check = MarketCheck(SearchScope.ROLE_ALONE.at(None), "q", False, (post,))

    roadmaps.store_market(roadmap, a_brief(), check, date(2026, 12, 7))

    (stored,) = snapshot_rows(session)[0].kept_posts()
    assert (stored.skills, stored.nice) == (post.skills, post.nice)
    assert (stored.candidates, stored.nice_candidates) == (("Zig",), ("Odin",))


def test_a_snapshot_stored_before_nice_candidates_reads_its_candidates_as_required(
    session: Session, graph: SkillGraph
) -> None:
    roadmaps, roadmap = planned(session, graph, "Git", "Docker")
    post = Post("ana", "Backend", "lever.co", None, "https://jobs.lever.co/ana/1")
    roadmaps.store_market(
        roadmap,
        a_brief(),
        MarketCheck(SearchScope.ROLE_ALONE.at(None), "q", False, (post,)),
        date(2026, 12, 7),
    )
    (row,) = snapshot_rows(session)
    row.posts = [
        {key: value for key, value in found.items() if key != "nice_candidates"}
        | {"candidates": ["Zig"]}
        for found in row.posts
    ]

    (stored,) = row.kept_posts()
    assert (stored.candidates, stored.nice_candidates) == (("Zig",), ())


# --- Target companies (#111, #171) -------------------------------------------------------


def test_two_simultaneous_adds_to_four_named_companies_store_exactly_five(
    engine: Engine, session: Session, graph: SkillGraph
) -> None:
    developer = developer_named(session)
    roadmap = roadmap_for(session, graph, developer, "Git")
    roadmaps = Roadmaps(session, graph, developer)
    for name in ("CareLink", "Pulsewise", "Medly", "Nordbank"):
        assert roadmaps.add_target_company(roadmap, name, None) is None
    developer_id, roadmap_id = developer.id, roadmap.id  # read here: never in the threads

    def add(name: str) -> str | None:
        with Session(engine) as own:
            theirs = Roadmaps(own, graph, own.get_one(Developer, developer_id))
            return theirs.add_target_company(own.get_one(Roadmap, roadmap_id), name, None)

    with first_writes_together(engine), ThreadPoolExecutor(max_workers=2) as pool:
        answers = list(pool.map(add, ["Shipfast", "Sixth Co"]))

    session.expire_all()
    assert len(roadmaps.target_companies(roadmap)) == 5
    assert sorted(answers, key=str) == [None, "Up to 5 target companies per roadmap."]


def test_two_simultaneous_removals_of_one_company_remove_it_once(
    engine: Engine, session: Session, graph: SkillGraph
) -> None:
    developer = developer_named(session)
    roadmap = roadmap_for(session, graph, developer, "Git")
    roadmaps = Roadmaps(session, graph, developer)
    assert roadmaps.add_target_company(roadmap, "CareLink", None) is None
    (company,) = roadmaps.target_companies(roadmap)
    developer_id, roadmap_id, company_id = developer.id, roadmap.id, company.id
    assert company_id is not None

    def remove(_: int) -> bool:
        with Session(engine) as own:
            theirs = Roadmaps(own, graph, own.get_one(Developer, developer_id))
            return theirs.remove_target_company(own.get_one(Roadmap, roadmap_id), company_id)

    with first_writes_together(engine), ThreadPoolExecutor(max_workers=2) as pool:
        answers = list(pool.map(remove, range(2)))

    session.expire_all()
    assert roadmaps.target_companies(roadmap) == []
    assert sorted(answers) == [False, True]


def test_of_two_additions_at_once_only_the_one_that_fits_the_path_limit_is_stored(
    engine: Engine, session: Session, graph: SkillGraph
) -> None:
    roadmaps, roadmap = planned(session, graph, "Git")
    version = roadmaps.latest_version(roadmap)
    assert version is not None
    room_for_one = Limits(path_steps=len(version.steps) + 1)
    developer_id, roadmap_id = roadmaps.developer.id, roadmap.id
    session.commit()  # end the read before the others write

    def add(name: str) -> str | None:
        with Session(engine) as own:
            theirs = Roadmaps(own, graph, own.get_one(Developer, developer_id), room_for_one)
            addition = gap.GapAdjustment.add(skill_id(graph, name), Level.BEGINNER)
            return theirs.add_adjustment(own.get_one(Roadmap, roadmap_id), addition)

    with first_writes_together(engine), ThreadPoolExecutor(2) as pool:
        refusals = list(pool.map(add, ["Docker", "Python"]))

    assert sorted(refusal is None for refusal in refusals) == [False, True]
    assert len(session.exec(select(GapAdjustment)).all()) == 1


def test_of_many_claims_at_once_one_gets_the_version_and_one_attempt_is_counted(
    engine: Engine, session: Session, graph: SkillGraph
) -> None:
    roadmaps, roadmap = planned(session, graph, "Git")
    version = roadmaps.latest_version(roadmap)
    assert version is not None
    version_id, developer_id = version.id, roadmaps.developer.id
    session.commit()  # end the read before the others write
    all_read = Barrier(4)

    def claim(_: int) -> int | None:
        with Session(engine) as own:
            theirs = Roadmaps(own, graph, own.get_one(Developer, developer_id))
            same_version = own.get_one(PathVersion, version_id)
            all_read.wait(timeout=10)
            return theirs.claim_enrichment(same_version)

    with ThreadPoolExecutor(4) as pool:
        claims = list(pool.map(claim, range(4)))

    assert sorted(claims, key=lambda attempt: attempt or 0) == [None, None, None, 1]
    session.expire_all()
    assert session.get_one(PathVersion, version_id).enrichment_attempts == 1


def test_older_ai_text_wins_over_a_newer_fallback_and_an_old_fallback_is_not_carried(
    session: Session, graph: SkillGraph
) -> None:
    roadmaps, roadmap = planned(session, graph, "Git")
    first = roadmaps.latest_version(roadmap)
    assert first is not None and roadmap.id is not None
    (git, *_) = first.steps
    git.store_text(WrittenText("AI objective", "AI checkpoint", "AI why now", "AI tip"))
    git.store_resources(None)
    assert first.id is not None

    def next_version(number: int) -> PathVersion:
        step = Step(**git.model_dump(exclude={"id", "path_version_id", "text_source"}))
        step.text_source = step.resources_source = TextSource.PENDING
        version = PathVersion(roadmap_id=roadmap.id or 0, number=number, steps=[step])
        session.add(version)
        return version

    second = next_version(2)
    second.steps[0].store_text(None)
    third = next_version(3)
    session.commit()

    roadmaps.carry_enrichment(third)

    (step,) = third.steps
    assert (step.text_source, step.objective) == (TextSource.AI, "AI objective")
    assert step.resources_source is TextSource.PENDING  # only version 1 fell back for good
