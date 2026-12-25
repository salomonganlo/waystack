"""Deleting a developer (#262): all of theirs and nothing else, tried again at the sign-in
service until it is done, and safe against their own requests under way."""

import asyncio
import json
import logging
import subprocess
import sys
import threading
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import suppress
from dataclasses import dataclass, field, replace
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import cast

import pytest
from sqlalchemy import Engine, update
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.orm.exc import StaleDataError
from sqlmodel import Session, col, select

from app.account_deletion import KEPT_FOR, SignInRemovals, delete_developer, wait_after
from app.accounts import AccountDeleted, Person, sign_in, signed_in
from app.auth.logto import LogtoUsers, SignInServiceUnavailable
from app.config import PROJECT_ROOT
from app.db import create_db_engine
from app.domain.path import StepStatus
from app.domain.profile import GoalType, Level
from app.domain.skill_graph import SkillGraph, load_skill_graph
from app.kept_usage import Fingerprints
from app.ledger import Ledger
from app.llm.asking import AIRequest
from app.llm.paid_calls import PaidCall
from app.models import (
    Account,
    AccountDeletion,
    CustomSkill,
    Developer,
    LedgerEntry,
    PathVersion,
    ProfileSkill,
    Roadmap,
    RoadmapTarget,
    Step,
    WebSession,
)
from app.roadmaps import Roadmaps
from app.skill_profile import custom_skill_named
from tests.databases import first_writes_together, needs_postgres, stored_rows

NOW = datetime(2026, 12, 25, 12, tzinfo=UTC)
TODAY = date(2026, 12, 25)
SECRET = "test-key-" * 4
FINGERPRINTS = Fingerprints.from_secret(SECRET)
ISSUER = "https://auth.example.com/oidc"
ADA = Person(ISSUER, "ada", "ada@example.com", email_verified=True, name="Ada Example")
BO = replace(ADA, subject="bo", email="bo@example.com", name="Bo Example")


@pytest.fixture(scope="module")
def graph() -> SkillGraph:
    return load_skill_graph(PROJECT_ROOT / "skills.json")


@pytest.fixture
def engine(database_url: str) -> Iterator[Engine]:
    engine = create_db_engine(database_url, busy_timeout_seconds=10)
    yield engine
    engine.dispose()


@dataclass
class FakeUsers:
    """The people of the sign-in service."""

    failures: int = 0
    asked: list[str] = field(default_factory=list[str])
    issuer: str = ISSUER

    async def delete(self, subject: str) -> None:
        self.asked.append(subject)
        if self.failures:
            self.failures -= 1
            raise SignInServiceUnavailable


@dataclass
class Clock:
    now: datetime = NOW

    def __call__(self) -> datetime:
        return self.now


def removals(engine: Engine, users: FakeUsers, clock: Clock) -> SignInRemovals:
    return SignInRemovals(engine, cast(LogtoUsers, users), clock)


def enter(engine: Engine, person: Person = ADA, now: datetime = NOW) -> int:
    with Session(engine) as session:
        raw = sign_in(session, person, FINGERPRINTS, now=now)
        found = signed_in(session, raw, now=now)
        assert found is not None and found.developer.id is not None
        return found.developer.id


def with_roadmap(engine: Engine, graph: SkillGraph, person: Person = ADA) -> int:
    """A new developer with a profile skill, a planned roadmap and a paid call."""
    developer_id = enter(engine, person)
    git = graph.find_by_name("Git")
    docker = graph.find_by_name("Docker")
    assert git and docker
    with Session(engine) as session:
        custom = session.exec(
            select(CustomSkill).where(CustomSkill.developer_id == developer_id)
        ).one()
        session.add(
            ProfileSkill(
                developer_id=developer_id, custom_skill_id=custom.id, level=Level.BEGINNER, years=1
            )
        )
        roadmap = Roadmap(
            developer_id=developer_id,
            goal_type=GoalType.ROLE,
            goal_text="Goal",
            is_active=True,
            targets=[
                RoadmapTarget(skill_id=skill.id, level=Level.BEGINNER, priority=1)
                for skill in (git, docker)
            ],
        )
        session.add(roadmap)
        session.commit()
        Roadmaps(session, graph, session.get_one(Developer, developer_id)).current_path(roadmap)
    Ledger(engine).reserve(a_call(), AIRequest(developer_id))
    return developer_id


def a_call() -> PaidCall:
    return PaidCall(kind="step text", provider="test", model="test-model", most=Decimal("0.01"))


def delete(engine: Engine, developer_id: int, now: datetime = NOW) -> None:
    with Session(engine) as session:
        delete_developer(session, developer_id, FINGERPRINTS, now=now)


def records(engine: Engine) -> list[AccountDeletion]:
    with Session(engine) as session:
        return list(session.exec(select(AccountDeletion)))


def record(engine: Engine) -> AccountDeletion:
    (found,) = records(engine)
    return found


# --- In the database -------------------------------------------------------------------------


def test_nothing_of_the_developer_is_left_and_the_others_keep_all(
    engine: Engine, graph: SkillGraph
) -> None:
    with_roadmap(engine, graph, BO)
    only_bo = stored_rows(engine)
    ada = with_roadmap(engine, graph)

    delete(engine, ada)

    after = stored_rows(engine)
    assert len(after.pop("account_deletion")) == 1
    assert len(after.pop("paid_call")) == 2  # what the site spent stays right
    del only_bo["account_deletion"], only_bo["paid_call"]
    assert after == only_bo
    with Session(engine) as session:
        payers = session.exec(select(LedgerEntry.developer_id)).all()
    assert payers.count(None) == 1


def test_a_second_deletion_changes_nothing(engine: Engine) -> None:
    ada = enter(engine)
    delete(engine, ada)
    before = stored_rows(engine)

    delete(engine, ada, NOW + timedelta(minutes=5))

    assert stored_rows(engine) == before


def test_an_error_half_way_deletes_nothing(
    engine: Engine, graph: SkillGraph, monkeypatch: pytest.MonkeyPatch
) -> None:
    ada = with_roadmap(engine, graph)
    before = stored_rows(engine)
    monkeypatch.setattr("app.account_deletion._OF_DEVELOPER", (ProfileSkill, RuntimeError))

    with pytest.raises(AttributeError):
        delete(engine, ada)

    assert stored_rows(engine) == before


def test_the_record_holds_no_name_and_no_email(engine: Engine) -> None:
    delete(engine, enter(engine))

    assert "example" not in str(stored_rows(engine)["account_deletion"]).replace(ISSUER, "")
    assert (record(engine).issuer, record(engine).subject) == (ISSUER, "ada")


# --- At the sign-in service ------------------------------------------------------------------


def test_until_the_service_is_done_the_person_is_refused_and_afterwards_too(
    engine: Engine,
) -> None:
    """The record outlives the removal: a sign-in that began before it must not open a new
    account. A new sign-up has another subject, so the same email works."""
    delete(engine, enter(engine))
    users, clock = FakeUsers(failures=1), Clock()
    trying = removals(engine, users, clock)

    assert not asyncio.run(trying.attempt(ISSUER, "ada"))
    with pytest.raises(AccountDeleted):
        enter(engine)
    assert record(engine).last_error == "SignInServiceUnavailable"

    assert asyncio.run(trying.attempt(ISSUER, "ada"))
    assert record(engine).sign_in_removed_at == NOW
    assert record(engine).last_error is None
    with pytest.raises(AccountDeleted):
        enter(engine)
    with Session(engine) as session:
        assert session.exec(select(Developer)).all() == []  # the refusals left nothing

    assert enter(engine, replace(ADA, subject="ada-again"))


def test_failures_are_tried_again_with_growing_waits(engine: Engine) -> None:
    delete(engine, enter(engine))
    users, clock = FakeUsers(failures=3), Clock()
    trying = removals(engine, users, clock)
    waits: list[timedelta] = []
    last = NOW

    while record(engine).sign_in_removed_at is None:
        due = record(engine).next_attempt_at
        clock.now = due - timedelta(seconds=1)
        asked = len(users.asked)
        asyncio.run(trying.attempt_due())
        assert len(users.asked) == asked  # not before its time
        waits.append(due - last)
        clock.now = last = due
        asyncio.run(trying.attempt_due())

    assert waits == [timedelta(minutes=m) for m in (1, 1, 2, 4)]
    assert record(engine).attempts == 4
    assert wait_after(1000) == timedelta(hours=6)


def test_a_crash_during_the_request_is_finished_later(engine: Engine) -> None:
    delete(engine, enter(engine))
    clock = Clock()

    class Crash(BaseException):
        pass

    class Dying(FakeUsers):
        async def delete(self, subject: str) -> None:
            raise Crash

    with pytest.raises(Crash):
        asyncio.run(removals(engine, Dying(), clock).attempt(ISSUER, "ada"))

    users = FakeUsers()
    clock.now += timedelta(minutes=1)
    asyncio.run(removals(engine, users, clock).attempt_due())
    assert users.asked == ["ada"]
    assert record(engine).sign_in_removed_at == clock.now


def test_a_late_failure_never_undoes_a_success(engine: Engine) -> None:
    delete(engine, enter(engine))
    clock = Clock()

    class Slow(FakeUsers):
        """Another process succeeds while this one waits."""

        async def delete(self, subject: str) -> None:
            await removals(engine, FakeUsers(), clock).attempt(ISSUER, subject)
            raise SignInServiceUnavailable

    assert asyncio.run(removals(engine, Slow(), clock).attempt(ISSUER, "ada"))

    assert record(engine).sign_in_removed_at == NOW
    assert record(engine).last_error is None


def test_a_deletion_that_hangs_is_reported_without_saying_who(
    engine: Engine, caplog: pytest.LogCaptureFixture
) -> None:
    delete(engine, enter(engine, replace(ADA, subject="ada-subject")))
    clock = Clock()
    trying = removals(engine, FakeUsers(failures=2), clock)

    asyncio.run(trying.attempt(ISSUER, "ada-subject"))
    clock.now += timedelta(hours=1)
    asyncio.run(trying.attempt(ISSUER, "ada-subject"))

    levels = [entry.levelno for entry in caplog.records if entry.name == "app.account_deletion"]
    assert levels == [logging.WARNING, logging.ERROR]
    assert "ada" not in caplog.text


def test_no_error_ends_the_trying(
    engine: Engine, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    delete(engine, enter(engine))
    monkeypatch.setattr("app.account_deletion.LOOK_EVERY_SECONDS", 0.01)

    class Broken(FakeUsers):
        async def delete(self, subject: str) -> None:
            self.asked.append(subject)
            if len(self.asked) == 2:
                twice.set()
            raise RuntimeError(f"about {subject}")

    users = Broken()
    twice = asyncio.Event()

    async def run() -> None:
        ticks = iter(range(1, 1000))  # each look is a day later, so each time it is due
        trying = SignInRemovals(
            engine, cast(LogtoUsers, users), lambda: NOW + timedelta(days=next(ticks))
        )
        loop = asyncio.create_task(trying.run())
        await asyncio.wait_for(twice.wait(), 10)
        loop.cancel()

    asyncio.run(run())
    assert "RuntimeError" in caplog.text
    assert "ada" not in caplog.text


def test_a_finished_record_goes_once_no_backup_can_bring_the_person_back(engine: Engine) -> None:
    delete(engine, enter(engine))
    clock = Clock()
    trying = removals(engine, FakeUsers(), clock)
    asyncio.run(trying.attempt(ISSUER, "ada"))

    clock.now = NOW + KEPT_FOR
    asyncio.run(trying.attempt_due())
    assert records(engine)
    clock.now += timedelta(seconds=1)
    asyncio.run(trying.attempt_due())
    assert not records(engine)


# --- Requests of theirs under way ------------------------------------------------------------


def test_a_request_that_waited_for_the_ai_stores_nothing_afterwards(
    engine: Engine, graph: SkillGraph
) -> None:
    """On both databases: SQLite checks the foreign keys because the engine asks it to."""
    ada = with_roadmap(engine, graph)
    with Session(engine) as waiting:
        roadmaps = Roadmaps(waiting, graph, waiting.get_one(Developer, ada))
        roadmap = roadmaps.active()
        assert roadmap is not None
        roadmap_id = roadmap.id
        waiting.commit()
        delete(engine, ada)

        waiting.add(
            RoadmapTarget(roadmap_id=roadmap_id, skill_id=1, level=Level.EXPERT, priority=1)
        )
        with pytest.raises(IntegrityError):
            waiting.commit()

    with pytest.raises(IntegrityError):  # nor does a paid call begin in their name
        Ledger(engine).reserve(a_call(), AIRequest(ada))


def _complete(roadmaps: Roadmaps) -> object:
    roadmap = roadmaps.active()
    assert roadmap is not None
    version = roadmaps.latest_version(roadmap)
    assert version is not None
    return roadmaps.complete(version.steps[0], StepStatus.DONE_SELF_REPORTED)


def _add_skill(roadmaps: Roadmaps) -> object:
    custom_skill_named(roadmaps.session, roadmaps.developer, roadmaps.graph, "Late Lang")
    roadmaps.session.commit()
    return None


def _store_ai_text(roadmaps: Roadmaps) -> object:
    roadmap = roadmaps.active()
    assert roadmap is not None
    version = roadmaps.latest_version(roadmap)
    assert version is not None
    roadmaps.session.exec(
        update(Step).where(col(Step.path_version_id) == version.id).values(objective="Late")
    )
    roadmaps.session.commit()
    return None


@needs_postgres
@pytest.mark.parametrize("deletion_leads", [True, False])
@pytest.mark.parametrize("write", [_complete, _add_skill, _store_ai_text])
def test_a_deletion_and_a_write_at_the_same_time_leave_nothing(
    engine: Engine,
    graph: SkillGraph,
    write: Callable[[Roadmaps], object],
    deletion_leads: bool,
) -> None:
    ada = with_roadmap(engine, graph)
    this_thread = threading.local()

    def deleting() -> None:
        this_thread.deletes = True
        delete(engine, ada)

    def writing() -> None:
        this_thread.deletes = False
        with Session(engine) as session:
            roadmaps = Roadmaps(session, graph, session.get_one(Developer, ada))
            try:
                write(roadmaps)
            except (SQLAlchemyError, StaleDataError):  # their developer was gone first
                session.rollback()

    with (
        first_writes_together(
            engine,
            pause_between_writes=0.02,
            leads=lambda: this_thread.deletes is deletion_leads,
        ),
        ThreadPoolExecutor(2) as threads,
    ):
        for request in [threads.submit(deleting), threads.submit(writing)]:
            request.result(timeout=30)

    left = stored_rows(engine)
    assert len(left.pop("account_deletion")) == len(left.pop("paid_call")) == 1
    del left["alembic_version"]
    assert not any(left.values()), {name for name, rows in left.items() if rows}


@needs_postgres
def test_a_paid_call_that_begins_meanwhile_loses_its_developer_or_is_refused(
    engine: Engine, graph: SkillGraph
) -> None:
    ada = with_roadmap(engine, graph)

    def calling() -> None:
        with suppress(IntegrityError):
            Ledger(engine).reserve(a_call(), AIRequest(ada))

    with first_writes_together(engine), ThreadPoolExecutor(2) as threads:
        for request in [threads.submit(delete, engine, ada), threads.submit(calling)]:
            request.result(timeout=30)

    with Session(engine) as session:
        assert set(session.exec(select(LedgerEntry.developer_id))) == {None}


@needs_postgres
def test_two_deletions_and_a_sign_in_at_once_leave_no_account(engine: Engine) -> None:
    ada = enter(engine)

    def entering() -> None:
        with suppress(AccountDeleted, AssertionError):  # refused, or deleted right after it
            enter(engine)

    with first_writes_together(engine, 3), ThreadPoolExecutor(3) as threads:
        requests = [threads.submit(delete, engine, ada) for _ in range(2)]
        for request in [*requests, threads.submit(entering)]:
            request.result(timeout=30)

    with Session(engine) as session:
        for table in (Account, Developer, WebSession, CustomSkill, PathVersion):
            assert session.exec(select(table)).all() == []
    assert len(records(engine)) == 1


# --- After a restored backup -----------------------------------------------------------------


def command(
    database_url: str, folder: Path, *args: str, **env: str
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(PROJECT_ROOT / "scripts" / "deletion_records.py"), *args],
        capture_output=True,
        text=True,
        cwd=folder,  # no .env there
        env={"DATABASE_URL": database_url, "APP_MODE": "hosted", "SESSION_SECRET": SECRET} | env,
        check=False,
    )


def test_deletions_are_carried_over_a_restored_backup(
    engine: Engine, database_url: str, tmp_path: Path
) -> None:
    ada, bo = enter(engine), enter(engine, BO)
    delete(engine, ada)
    asyncio.run(removals(engine, FakeUsers(), Clock()).attempt(ISSUER, "ada"))
    saved = tmp_path / "deletions.jsonl"
    saved.write_text(command(database_url, tmp_path).stdout)
    assert json.loads(saved.read_text()).keys() == {"issuer", "subject", "requested_at"}

    with Session(engine) as session:  # the backup, from before the deletion
        session.delete(session.exec(select(AccountDeletion)).one())
        session.commit()
    assert enter(engine) != bo

    for _ in range(2):
        applied = command(database_url, tmp_path, "--apply", str(saved))
        assert applied.returncode == 0, applied.stderr
    with Session(engine) as session:
        assert session.exec(select(Developer.id)).all() == [bo]
    assert record(engine).sign_in_removed_at is None  # the app asks the service again
    assert record(engine).requested_at == NOW


def test_applying_again_keeps_the_same_of_the_ai_use(
    engine: Engine, graph: SkillGraph, database_url: str, tmp_path: Path
) -> None:
    """The backup is from before the deletion: the calls are the developer's again."""
    now = datetime.now(UTC)
    with_roadmap(engine, graph)
    line = {"issuer": ISSUER, "subject": "ada", "requested_at": now.isoformat()}
    (tmp_path / "deletions.jsonl").write_text(json.dumps(line))
    apply = ("--apply", str(tmp_path / "deletions.jsonl"))

    for wrong in ({"APP_MODE": "local"}, {"SESSION_SECRET": ""}):
        refused = command(database_url, tmp_path, *apply, **wrong)
        assert refused.returncode == 1
        assert "SESSION_SECRET" in refused.stderr
        assert not records(engine)

    for _ in range(2):
        assert command(database_url, tmp_path, *apply).returncode == 0
        with Session(engine) as session:
            (call,) = session.exec(select(LedgerEntry))
        assert (call.developer_id, call.email_fingerprint) == (
            None,
            FINGERPRINTS.of("ada@example.com"),
        )


def test_a_damaged_file_deletes_nobody(engine: Engine, database_url: str, tmp_path: Path) -> None:
    enter(engine)
    good = json.dumps({"issuer": ISSUER, "subject": "ada", "requested_at": NOW.isoformat()})
    (tmp_path / "bad.jsonl").write_text(f"{good}\nada\n")

    refused = command(database_url, tmp_path, "--apply", str(tmp_path / "bad.jsonl"))

    assert refused.returncode == 1
    assert "line 2" in refused.stderr
    assert enter(engine)
    assert not records(engine)
