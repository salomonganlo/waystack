"""Deleting a developer at once and for good (#262, D61): first here, then at the sign-in service.

    delete_developer(session, developer_id, fingerprints, now=now)  # one transaction
    gone = await removals.attempt(issuer, subject)  # hosted: False, it is tried again later

The transaction that deletes a developer with an account leaves an `AccountDeletion`: it refuses
every sign-in of that person, and the app tries again at the sign-in service, a crash
in between included, until they are gone there too.
"""

import asyncio
import logging
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Final

import sqlalchemy as sa
from fastapi.concurrency import run_in_threadpool
from sqlalchemy import Engine
from sqlalchemy.exc import OperationalError
from sqlmodel import Session, SQLModel, col, select

from app.auth.logto import LogtoUsers, RemovalFailed
from app.db import insert_into
from app.kept_usage import Fingerprints, forget_ended_months, lock_email, release
from app.models import (
    Account,
    AccountDeletion,
    CustomSkill,
    Developer,
    DomainExperience,
    EvidenceSubmission,
    GapAdjustment,
    MarketSnapshot,
    PathChange,
    PathVersion,
    ProductNeeds,
    ProfileSkill,
    Roadmap,
    RoadmapFollowUp,
    RoadmapTarget,
    RunningCheck,
    Step,
    TargetCompany,
    WebSession,
)

logger = logging.getLogger(__name__)

LOOK_EVERY_SECONDS = 30.0
FIRST_WAIT = timedelta(minutes=1)
LONGEST_WAIT = timedelta(hours=6)
ALERT_AFTER = timedelta(hours=1)
KEPT_FOR = timedelta(days=35)
"""How long a finished record stays: longer than any backup, so a restore can delete again."""
TRIES = 3
_DEADLOCK: Final = "40P01"

_OF_ROADMAP = (
    RoadmapTarget,
    RoadmapFollowUp,
    GapAdjustment,
    TargetCompany,
    ProductNeeds,
    MarketSnapshot,
    EvidenceSubmission,
    RunningCheck,
)
_OF_DEVELOPER = (ProfileSkill, DomainExperience, CustomSkill, WebSession, Account)


def delete_developer(
    session: Session, developer_id: int, fingerprints: Fingerprints | None, *, now: datetime
) -> None:
    """Delete the developer and all they own, together or not at all. With an account it also
    leaves the deletion record, and what they used of this month's AI allowance under a
    fingerprint of their email; `fingerprints` is None in local mode, which keeps nothing. Nothing
    happens when they are gone already."""
    for left in reversed(range(TRIES)):
        session.rollback()  # what this request read may have changed since
        try:
            _delete(session, developer_id, fingerprints, now)
            session.commit()
        except OperationalError as error:
            # A request of theirs held one of the rows and waited for another: once more.
            if left == 0 or getattr(error.orig, "sqlstate", None) != _DEADLOCK:
                raise
        else:
            return


def delete_again(
    session: Session,
    issuer: str,
    subject: str,
    fingerprints: Fingerprints,
    *,
    requested_at: datetime,
    now: datetime,
) -> None:
    """Repeat a deletion after a restored backup may have brought the person back, here and
    at the sign-in service."""
    developer_id = session.exec(
        select(Account.developer_id).where(Account.issuer == issuer, Account.subject == subject)
    ).first()
    if developer_id is not None:
        delete_developer(session, developer_id, fingerprints, now=now)
    _record(session, issuer, subject, requested_at=requested_at, now=now)
    session.commit()


def _delete(
    session: Session, developer_id: int, fingerprints: Fingerprints | None, now: datetime
) -> None:
    """Requests of the developer may be writing. On Postgres the locks make this wait for
    those that have begun, and those that come later find their developer gone (a foreign key
    refuses the row). In the order of a sign-in (account, email, developer) and of the other writers
    (developer, roadmap, path version). On SQLite the first statement, which changes nothing,
    locks out every other writer."""
    session.exec(
        sa.update(Account)
        .where(col(Account.developer_id) == developer_id)
        .values(last_active_at=Account.last_active_at)
        .execution_options(synchronize_session=False)
    )
    account = session.exec(
        select(Account).where(Account.developer_id == developer_id).with_for_update()
    ).first()
    if account is not None:
        _record(session, account.issuer, account.subject, requested_at=now, now=now)
        if fingerprints is not None:
            lock_email(session, account.email, fingerprints)
    session.exec(select(Developer.id).where(Developer.id == developer_id).with_for_update()).all()
    # After the lock above, so that a call that has just begun counts too.
    release(session, developer_id, account.email if account else None, fingerprints, now=now)
    roadmaps = session.exec(
        select(Roadmap.id)
        .where(Roadmap.developer_id == developer_id)
        .order_by(col(Roadmap.id))
        .with_for_update()
    ).all()
    versions = session.exec(
        select(PathVersion.id)
        .where(col(PathVersion.roadmap_id).in_(roadmaps))
        .order_by(col(PathVersion.id))
        .with_for_update()
    ).all()
    for table in (Step, PathChange):
        _delete_from(session, table, col(table.path_version_id).in_(versions))
    _delete_from(session, PathVersion, col(PathVersion.id).in_(versions))
    for table in _OF_ROADMAP:
        _delete_from(session, table, col(table.roadmap_id).in_(roadmaps))
    _delete_from(session, Roadmap, col(Roadmap.id).in_(roadmaps))
    for table in _OF_DEVELOPER:
        _delete_from(session, table, col(table.developer_id) == developer_id)
    _delete_from(session, Developer, col(Developer.id) == developer_id)


def _delete_from(session: Session, table: type[SQLModel], which: sa.ColumnElement[bool]) -> None:
    session.exec(sa.delete(table).where(which).execution_options(synchronize_session=False))


def _record(
    session: Session, issuer: str, subject: str, *, requested_at: datetime, now: datetime
) -> None:
    """Note the deletion, still to be done at the sign-in service. The request that deletes
    tries at once; the app's own tries start a little later, so the two do not meet."""
    values = {
        "requested_at": requested_at,
        "sign_in_removed_at": None,
        "attempts": 0,
        "next_attempt_at": now + FIRST_WAIT,
        "last_error": None,
    }
    session.exec(
        insert_into(session, AccountDeletion)
        .values(issuer=issuer, subject=subject, **values)
        .on_conflict_do_update(index_elements=["issuer", "subject"], set_=values)
    )


def wait_after(attempts: int) -> timedelta:
    """How long to wait after so many attempts: twice as long each time."""
    return min(FIRST_WAIT * 2 ** min(attempts, 16), LONGEST_WAIT)


def _utc_now() -> datetime:
    return datetime.now(UTC)


class SignInRemovals:
    """Finishes the deletions: at the sign-in service, and once a month ends, with what was kept
    of it for the AI allowance."""

    def __init__(
        self, engine: Engine, users: LogtoUsers, clock: Callable[[], datetime] = _utc_now
    ) -> None:
        self._engine = engine
        self._users = users
        self._clock = clock

    async def attempt(self, issuer: str, subject: str) -> bool:
        """Delete the person there now: whether they are gone. If not, `run` goes on."""
        attempts = await run_in_threadpool(self._claim, issuer, subject)
        if attempts is None:
            return await run_in_threadpool(self._is_done, issuer, subject)
        try:
            await self._users.delete(subject)
        except RemovalFailed as error:
            return await run_in_threadpool(self._failed, issuer, subject, attempts, error)
        await run_in_threadpool(self._done, issuer, subject)
        return True

    async def run(self) -> None:
        """Do whatever is due, for as long as the app runs, whatever goes wrong once."""
        while True:
            for work in (self.forget_ended_months, self.attempt_due):
                try:
                    await work()
                except Exception as error:
                    logger.error("Deletions: %s failed (%s)", work.__name__, type(error).__name__)
            await asyncio.sleep(LOOK_EVERY_SECONDS)

    async def forget_ended_months(self) -> None:
        """Remove the email fingerprints of the months that are over."""
        await run_in_threadpool(self._forget)

    def _forget(self) -> None:
        with Session(self._engine) as session:
            forget_ended_months(session, now=self._clock())

    async def attempt_due(self) -> None:
        """One try for each deletion whose turn it is."""
        for issuer, subject in await run_in_threadpool(self._due):
            await self.attempt(issuer, subject)

    def _due(self) -> list[tuple[str, str]]:
        """The deletions to try now. Finished ones older than every backup are removed."""
        now = self._clock()
        with Session(self._engine) as session:
            due = session.exec(
                select(AccountDeletion.issuer, AccountDeletion.subject)
                .where(
                    AccountDeletion.issuer == self._users.issuer,
                    col(AccountDeletion.sign_in_removed_at).is_(None),
                    col(AccountDeletion.next_attempt_at) <= now,
                )
                .order_by(col(AccountDeletion.next_attempt_at))
            ).all()
            old = col(AccountDeletion.sign_in_removed_at) < now - KEPT_FOR
            if session.exec(select(AccountDeletion.issuer).where(old)).first() is not None:
                _delete_from(session, AccountDeletion, old)
                session.commit()
            return list(due)

    def _claim(self, issuer: str, subject: str) -> int | None:
        """Count an attempt before it is made; which one it is, or None when there is nothing to
        do or another process was quicker. If the app stops during it, the next one is due."""
        now = self._clock()
        with Session(self._engine) as session:
            record = session.get(AccountDeletion, (issuer, subject))
            if record is None or record.sign_in_removed_at is not None:
                return None
            attempts = record.attempts + 1
            claimed = session.exec(
                sa.update(AccountDeletion)
                .where(
                    *_this(issuer, subject),
                    col(AccountDeletion.attempts) == record.attempts,
                    col(AccountDeletion.sign_in_removed_at).is_(None),
                )
                .values(attempts=attempts, next_attempt_at=now + wait_after(attempts - 1))
                .execution_options(synchronize_session=False)
            )
            session.commit()
            return attempts if claimed.rowcount == 1 else None

    def _is_done(self, issuer: str, subject: str) -> bool:
        with Session(self._engine) as session:
            record = session.get(AccountDeletion, (issuer, subject))
            return record is not None and record.sign_in_removed_at is not None

    def _done(self, issuer: str, subject: str) -> None:
        self._store(issuer, subject, sign_in_removed_at=self._clock(), last_error=None)

    def _failed(self, issuer: str, subject: str, attempts: int, error: RemovalFailed) -> bool:
        """Note why. True if another process has deleted them there meanwhile."""
        kind = type(error).__name__
        self._store(issuer, subject, last_error=kind)
        with Session(self._engine) as session:
            record = session.get(AccountDeletion, (issuer, subject))
        if record is None or record.sign_in_removed_at is not None:
            return True
        late = self._clock() - record.requested_at >= ALERT_AFTER
        logger.log(
            logging.ERROR if late else logging.WARNING,
            "A deleted account is still at the sign-in service after %s attempts (%s)",
            attempts,
            kind,
        )
        return False

    def _store(self, issuer: str, subject: str, **values: object) -> None:
        with Session(self._engine) as session:
            session.exec(
                sa.update(AccountDeletion)
                .where(*_this(issuer, subject), col(AccountDeletion.sign_in_removed_at).is_(None))
                .values(**values)
                .execution_options(synchronize_session=False)
            )
            session.commit()


def _this(issuer: str, subject: str) -> tuple[sa.ColumnElement[bool], ...]:
    return col(AccountDeletion.issuer) == issuer, col(AccountDeletion.subject) == subject
