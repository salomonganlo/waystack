"""The claim of a market check, a product needs ranking or an evidence review: one request at a
time makes it."""

import asyncio
import threading
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import Engine
from sqlmodel import Session, create_engine

from app.agent.market import MarketBrief
from app.agent.product_needs import NeedsBrief
from app.db import connect_args, migrate_to_head
from app.domain.evidence import Evidence
from app.domain.profile import GoalType
from app.domain.target_companies import NamedCompany
from app.llm.failures import AIResult
from app.models import Developer, Roadmap
from app.running_checks import (
    RUNNING,
    Claimed,
    Elsewhere,
    claim_check,
    claimed_or_answered,
    end_check,
    ending_if_it_breaks,
)
from tests.databases import needs_postgres

MARKET = MarketBrief("Backend developer", "fintech", None, 20, {})
NEEDS = NeedsBrief("A booking app", (), (13,), {})
EVIDENCE = Evidence(text="I built a small API with two endpoints.")
LEASE = timedelta(minutes=1)

type Brief = MarketBrief | NeedsBrief | Evidence


def now() -> datetime:
    return datetime.now(UTC)


@pytest.fixture
def engine(database_url: str) -> Iterator[Engine]:
    """A migrated database with roadmaps 1 and 2."""
    engine = create_engine(database_url, connect_args=connect_args(database_url, 10))
    migrate_to_head(engine)
    with Session(engine) as session:
        session.add(Developer(display_name="Dev", email="dev@example.com"))
        session.commit()
        for active in (True, False):
            session.add(
                Roadmap(
                    developer_id=1,
                    goal_type=GoalType.ROLE,
                    goal_text="Goal",
                    is_active=active,
                    template_id=str(active),
                )
            )
            session.commit()
    yield engine
    engine.dispose()


def claim(
    engine: Engine,
    brief: Brief = MARKET,
    roadmap_id: int = 1,
    since: datetime | None = None,
    lease: timedelta = LEASE,
) -> Claimed[Brief] | Elsewhere:
    with Session(engine) as session:
        return claim_check(session, roadmap_id, brief, since or now(), lease)


def claimed(engine: Engine, brief: Brief = MARKET) -> Claimed[object]:
    result = claim(engine, brief)
    assert isinstance(result, Claimed)
    return result


def end(engine: Engine, check: Claimed[object], *, answered: bool) -> None:
    with Session(engine) as session:
        end_check(session, check.id, AIResult("found" if answered else None))


def test_the_same_check_runs_once_at_a_time(engine: Engine) -> None:
    claimed(engine)

    assert claim(engine) is RUNNING
    assert claim(engine, replace(MARKET, skill_names={1: "Git"})) is RUNNING


@pytest.mark.parametrize(
    "brief",
    [
        replace(MARKET, target_domain="healthtech"),
        replace(MARKET, companies=(NamedCompany("CareLink", "carelink"),)),
        NEEDS,
        EVIDENCE,
    ],
)
def test_another_question_is_asked_at_once(engine: Engine, brief: Brief) -> None:
    claimed(engine)

    assert isinstance(claim(engine, brief), Claimed)


def test_other_evidence_waits_for_the_review_that_runs(engine: Engine) -> None:
    claimed(engine, EVIDENCE)

    assert claim(engine, Evidence(text="I solved two merge conflicts by hand.")) is RUNNING


def test_another_roadmap_is_checked_at_once(engine: Engine) -> None:
    claimed(engine)

    assert isinstance(claim(engine, roadmap_id=2), Claimed)


def test_a_claim_leaves_nothing_open_that_could_still_fail(engine: Engine) -> None:
    """So a route that only gives its connection back after the claim cannot lose the claim."""
    with Session(engine) as session:
        assert isinstance(claim_check(session, 1, MARKET, now(), LEASE), Claimed)

        assert not session.in_transaction()


def test_an_answer_counts_for_the_requests_that_came_before_it(engine: Engine) -> None:
    before = now()
    end(engine, claimed(engine), answered=True)

    assert claim(engine, since=before) == Elsewhere(answered=True)
    assert isinstance(claim(engine), Claimed)  # a later click asks again


def test_a_failed_check_leaves_the_next_request_to_make_it(engine: Engine) -> None:
    before = now()
    end(engine, claimed(engine), answered=False)

    assert isinstance(claim(engine, since=before), Claimed)


@pytest.mark.parametrize("answered", [False, True])
def test_a_check_that_breaks_ends_its_claim_and_keeps_an_answer(
    engine: Engine, answered: bool
) -> None:
    before = now()

    async def run() -> None:
        with Session(engine) as session:
            check = claimed(engine)
            async with ending_if_it_breaks(session, check):
                if answered:
                    end(engine, check, answered=True)
                raise asyncio.CancelledError

    with pytest.raises(asyncio.CancelledError):
        asyncio.run(run())

    after = claim(engine, since=before)
    assert after == Elsewhere(answered=True) if answered else isinstance(after, Claimed)


def test_the_claim_of_a_request_that_died_ends_by_itself(engine: Engine) -> None:
    dead = claim(engine, lease=timedelta(0))
    assert isinstance(dead, Claimed)

    assert isinstance(claim(engine), Claimed)

    end(engine, dead, answered=True)  # it comes back too late: the other one still runs
    assert claim(engine) is RUNNING


@pytest.mark.parametrize(("wait_seconds", "disconnected"), [(0.0, False), (30.0, True)])
def test_a_request_stops_waiting_at_its_deadline_or_when_nobody_listens(
    wait_seconds: float, disconnected: bool
) -> None:
    async def is_disconnected() -> bool:
        return disconnected

    async def run() -> Claimed[object] | Elsewhere | None:
        async with asyncio.timeout(5):
            return await claimed_or_answered(lambda _: RUNNING, wait_seconds, is_disconnected)

    assert asyncio.run(run()) is RUNNING


@needs_postgres
def test_of_simultaneous_requests_one_makes_the_check(engine: Engine) -> None:
    together = threading.Barrier(12, timeout=20)

    def arrive(_: int) -> bool:
        together.wait()
        return isinstance(claim(engine), Claimed)

    with ThreadPoolExecutor(max_workers=12) as pool:
        assert sum(pool.map(arrive, range(12))) == 1
