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
from sqlmodel import Session, SQLModel, col, select

from app.account_deletion import (
    _NAME_A_SKILL,  # pyright: ignore[reportPrivateUsage]
    KEPT_FOR,
    SignInRemovals,
    delete_developer,
    wait_after,
)
from app.accounts import AccountDeleted, Person, sign_in, signed_in
from app.auth.logto import LogtoUsers, ManagementAccessRefused, SignInServiceUnavailable
from app.config import PROJECT_ROOT
from app.db import create_db_engine
from app.domain.gap import AdjustmentKind
from app.domain.path import StepStatus
from app.domain.profile import GoalType, Level
from app.domain.skill_graph import SkillGraph, load_skill_graph, skill_name_key
from app.kept_usage import Fingerprints
from app.ledger import Ledger
from app.llm.asking import AIRequest
from app.llm.paid_calls import PaidCall
from app.models import (
    Account,
    AccountDeletion,
    CustomSkill,
    Developer,
    GapAdjustment,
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
from tests.databases import SERVER, first_writes_together, needs_postgres, stored_rows
from tests.scratch_repo import load_script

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
    access: list[Exception | None] = field(default_factory=list[Exception | None])  # each answer
    checks: int = 0

    async def check_access(self) -> None:
        self.checks += 1
        if self.access and (error := self.access.pop(0)):
            raise error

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


def test_every_table_that_names_a_custom_skill_is_known() -> None:
    naming = {
        table.name
        for table in SQLModel.metadata.tables.values()
        if any(key.column.table.name == "custom_skills" for key in table.foreign_keys)
    }
    assert naming == {str(table.__tablename__) for table in _NAME_A_SKILL}


@pytest.mark.parametrize(
    ("taken", "given"),
    [
        ((), "Unknown skill {}"),
        (("unknown SKILL {}", "Unknown skill {} (2)"), "Unknown skill {} (3)"),
    ],
)
def test_rows_of_others_that_name_a_deleted_skill_do_not_stop_the_deletion(
    engine: Engine, graph: SkillGraph, taken: tuple[str, ...], given: str
) -> None:
    """Only a damaged database has such rows. The other developer keeps theirs."""
    ada, bo = with_roadmap(engine, graph), with_roadmap(engine, graph, BO)
    with Session(engine) as session:
        skill = CustomSkill(developer_id=ada, name="Ada Lang", name_key="ada lang")
        session.add(skill)
        session.commit()
        assert skill.id is not None
        skill_id = skill.id
        for name in taken:
            name = name.format(skill_id)
            session.add(CustomSkill(developer_id=bo, name=name, name_key=skill_name_key(name)))
        roadmap = session.exec(select(Roadmap).where(Roadmap.developer_id == bo)).one()
        step = session.exec(
            select(Step).join(PathVersion).where(PathVersion.roadmap_id == roadmap.id)
        ).first()
        rating = session.exec(select(ProfileSkill).where(ProfileSkill.developer_id == bo)).one()
        assert roadmap.id is not None and step is not None
        step.skill_id, step.custom_skill_id = None, skill_id
        rating.custom_skill_id = skill_id
        session.add_all(
            [
                step,
                rating,
                GapAdjustment(
                    roadmap_id=roadmap.id,
                    custom_skill_id=skill_id,
                    kind=AdjustmentKind.EXCLUDE,
                    created_at=NOW,
                ),
            ]
        )
        session.commit()
    before = stored_rows(engine)

    delete(engine, ada)

    after = stored_rows(engine)
    for table in ("profileskill", "gapadjustment", "step"):
        kept = [row for row in after[table] if row in before[table]]
        assert kept == after[table] and any(skill_id in row for row in kept)
    with Session(engine) as session:
        assert session.get(Developer, ada) is None
        left = session.get_one(CustomSkill, skill_id)
        assert (left.developer_id, left.name) == (bo, given.format(skill_id))
    assert "Ada Lang" not in str(after)


@pytest.mark.skipif(SERVER is not None, reason="Postgres holds no orphans")
def test_an_orphaned_step_that_names_a_deleted_skill_goes(
    engine: Engine, graph: SkillGraph
) -> None:
    ada = with_roadmap(engine, graph)
    with engine.connect() as connection:
        connection.exec_driver_sql("PRAGMA foreign_keys=OFF")
        connection.exec_driver_sql(
            "UPDATE step SET path_version_id = 999, skill_id = NULL, custom_skill_id ="
            " (SELECT min(id) FROM custom_skills) WHERE id = (SELECT min(id) FROM step)"
        )
        connection.commit()
        connection.exec_driver_sql("PRAGMA foreign_keys=ON")

    delete(engine, ada)

    left = stored_rows(engine)
    assert left["developer"] == left["step"] == left["custom_skills"] == []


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


def run_for_a_moment(
    trying: SignInRemovals,
    monkeypatch: pytest.MonkeyPatch,
    *,
    once: Callable[[], bool] = lambda: True,
) -> None:
    """The app's background task, with many looks: for a moment after `once` holds, however
    long a slow machine takes to get there."""
    monkeypatch.setattr("app.account_deletion.LOOK_EVERY_SECONDS", 0.01)

    async def run() -> None:
        running = asyncio.create_task(trying.run())
        try:
            for _ in range(6000):  # a minute: only a test that hangs ever waits for so long
                if once():
                    break
                await asyncio.sleep(0.01)
            with pytest.raises(TimeoutError):
                await asyncio.wait_for(running, 0.5)
        finally:
            running.cancel()

    asyncio.run(run())


def errors(caplog: pytest.LogCaptureFixture) -> list[str]:
    return [entry.getMessage() for entry in caplog.records if entry.levelno == logging.ERROR]


def test_a_refused_access_is_an_error_at_once(
    engine: Engine, caplog: pytest.LogCaptureFixture
) -> None:
    delete(engine, enter(engine))

    class Refusing(FakeUsers):
        async def delete(self, subject: str) -> None:
            raise ManagementAccessRefused

    assert not asyncio.run(removals(engine, Refusing(), Clock()).attempt(ISSUER, "ada"))
    assert "ManagementAccessRefused" in errors(caplog)[0]


def test_a_refused_access_is_said_once_after_the_start_also_when_the_service_was_down(
    engine: Engine, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    users = FakeUsers(access=[SignInServiceUnavailable(), ManagementAccessRefused()])

    run_for_a_moment(removals(engine, users, Clock()), monkeypatch, once=lambda: users.checks >= 2)

    assert users.checks == 2
    (said,) = errors(caplog)
    assert "LOGTO_MANAGEMENT_APP_ID" in said


def test_a_record_of_another_issuer_is_reported_and_never_asked_about(
    engine: Engine, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """The same ID may be somebody else's at the configured issuer."""
    delete(engine, enter(engine))
    users = FakeUsers(issuer="https://new.example.com/oidc")
    trying = removals(engine, users, Clock(NOW + timedelta(days=1)))

    run_for_a_moment(trying, monkeypatch, once=lambda: bool(errors(caplog)))
    assert len(errors(caplog)) == 1
    assert not asyncio.run(trying.attempt(ISSUER, "ada"))

    assert users.asked == []
    assert record(engine).attempts == 0
    assert all("another OIDC_ISSUER" in said for said in errors(caplog))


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
        env={
            "DATABASE_URL": database_url,
            "APP_MODE": "hosted",
            "SESSION_SECRET": SECRET,
            "OIDC_ISSUER": ISSUER,
        }
        | env,
        check=False,
    )


def saved_as(folder: Path, *subjects: str, count: int | None = None, at: datetime = NOW) -> Path:
    """A file as the script saves it."""
    header = {
        "waystack_deletions": 1,
        "saved_at": at.isoformat(),
        "count": len(subjects) if count is None else count,
    }
    lines = [{"issuer": ISSUER, "subject": s, "requested_at": at.isoformat()} for s in subjects]
    file = folder / "deletions.jsonl"
    file.write_text("".join(f"{json.dumps(line)}\n" for line in [header, *lines]))
    return file


def test_deletions_are_carried_over_a_restored_backup(
    engine: Engine, database_url: str, tmp_path: Path
) -> None:
    ada, bo = enter(engine), enter(engine, BO)
    delete(engine, ada)
    asyncio.run(removals(engine, FakeUsers(), Clock()).attempt(ISSUER, "ada"))
    file = tmp_path / "deletions.jsonl"
    file.write_text("the earlier copy")
    assert command(database_url, tmp_path, "--save", str(file)).returncode == 0
    header, line = map(json.loads, file.read_text().splitlines())
    assert header["count"] == 1
    assert line.keys() == {"issuer", "subject", "requested_at"}
    assert file.stat().st_mode & 0o077 == 0  # personal data

    with Session(engine) as session:  # the backup, from before the deletion
        session.delete(session.exec(select(AccountDeletion)).one())
        session.commit()
    back = enter(engine)

    shown = command(database_url, tmp_path, "--apply", str(file))
    assert shown.returncode == 0, shown.stderr
    assert f"developer {back}" in shown.stdout
    assert "Would delete 1 of 1" in shown.stdout
    with Session(engine) as session:
        assert len(session.exec(select(Developer)).all()) == 2  # only shown

    for outcome in ("Deleted: 1. Not found in this database: 0", "Deleted: 0. Not found in this"):
        applied = command(database_url, tmp_path, "--apply", str(file), "--yes")
        assert applied.returncode == 0, applied.stderr
        assert outcome in applied.stdout
    with Session(engine) as session:
        assert session.exec(select(Developer.id)).all() == [bo]
    assert record(engine).sign_in_removed_at is None  # the app asks the service again
    assert record(engine).requested_at == NOW


def test_applying_again_keeps_the_same_of_the_ai_use(
    engine: Engine, graph: SkillGraph, database_url: str, tmp_path: Path
) -> None:
    """The backup is from before the deletion: the calls are the developer's again."""
    with_roadmap(engine, graph)
    apply = ("--apply", str(saved_as(tmp_path, "ada", at=datetime.now(UTC))), "--yes")

    for wrong in ({"APP_MODE": "local"}, {"SESSION_SECRET": ""}, {"OIDC_ISSUER": ""}):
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


@pytest.mark.parametrize(
    "damage",
    [
        lambda text: "",
        lambda text: text.split("\n", 1)[1],  # no header
        lambda text: text.rsplit("\n", 2)[0],  # the last line is missing
        lambda text: text[:-20],  # or cut
        lambda text: text.replace('"bo"', '""'),
        lambda text: text.replace('"bo"', '" "'),
        lambda text: text.replace('"bo"', r'"b\u0000o"'),  # NUL, which Postgres cannot hold
    ],
)
def test_a_damaged_file_deletes_nobody(
    engine: Engine, database_url: str, tmp_path: Path, damage: Callable[[str], str]
) -> None:
    enter(engine)
    file = saved_as(tmp_path, "ada", "bo")
    file.write_text(damage(file.read_text()))

    refused = command(database_url, tmp_path, "--apply", str(file), "--yes")

    assert refused.returncode == 1
    assert "Nothing was deleted" in refused.stderr
    assert "Traceback" not in refused.stderr
    assert enter(engine)
    assert not records(engine)


def test_a_genuine_zero_is_complete(engine: Engine, database_url: str, tmp_path: Path) -> None:
    file = tmp_path / "none.jsonl"
    assert command(database_url, tmp_path, "--save", str(file)).returncode == 0

    applied = command(database_url, tmp_path, "--apply", str(file), "--yes")

    assert applied.returncode == 0
    assert "Deleted: 0" in applied.stdout


def test_a_failed_save_leaves_the_earlier_copy(tmp_path: Path) -> None:
    file = tmp_path / "deletions.jsonl"
    file.write_text("the earlier copy")

    failed = command(f"sqlite:///{tmp_path}/empty.db", tmp_path, "--save", str(file))

    assert failed.returncode == 1
    assert file.read_text() == "the earlier copy"
    assert {found.name for found in tmp_path.iterdir()} <= {"deletions.jsonl", "empty.db"}


def test_a_save_that_breaks_off_leaves_the_earlier_copy(tmp_path: Path) -> None:
    script = load_script("deletion_records")

    class FullDisk(script.Saved):
        def model_dump_json(self, **_: object) -> str:
            raise OSError("no space left")

    values = {"issuer": ISSUER, "subject": "ada", "requested_at": NOW}
    deletions = [script.Saved(**values)] * 5000 + [FullDisk(**values)]  # more than a buffer
    file = tmp_path / "deletions.jsonl"
    file.write_text("the earlier copy")

    with pytest.raises(OSError, match="no space left"):
        script.save(file, deletions)

    assert file.read_text() == "the earlier copy"
    assert list(tmp_path.iterdir()) == [file]


def test_a_repeated_deletion_is_shown_and_done_once(
    engine: Engine, database_url: str, tmp_path: Path
) -> None:
    ada = enter(engine)
    file = str(saved_as(tmp_path, "ada", "ada", "gone"))

    shown = command(database_url, tmp_path, "--apply", file).stdout
    done = command(database_url, tmp_path, "--apply", file, "--yes").stdout

    assert shown.count(f"developer {ada},") == 1
    assert "Would delete 1 of 2 again; 1 are not in this database" in shown
    assert "Deleted: 1. Not found in this database: 1." in done


def test_the_script_says_who_the_app_will_never_remove(
    engine: Engine, database_url: str, tmp_path: Path
) -> None:
    applied = command(
        database_url,
        tmp_path,
        "--apply",
        str(saved_as(tmp_path, "ada")),
        "--yes",
        OIDC_ISSUER="https://new.example.com/oidc",
    )

    assert applied.returncode == 0
    assert "1 of them belong to another sign-in service" in applied.stderr
