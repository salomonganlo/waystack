"""Deleting a developer at once and for good (#262, D61): first here, then at the sign-in service.

    delete_developer(session, developer_id, fingerprints, now=now)  # one transaction
    gone = await removals.attempt(issuer, subject)  # hosted: False, it is tried again later

The transaction that deletes a developer with an account leaves an `AccountDeletion`: it refuses
every sign-in of that person, and the app tries again at the sign-in service, a crash
in between included, until they are gone there too.
"""

import asyncio
import itertools
import logging
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Final

import sqlalchemy as sa
from fastapi.concurrency import run_in_threadpool
from sqlalchemy import Engine
from sqlalchemy.exc import OperationalError
from sqlmodel import Session, SQLModel, col, select

from app.auth.logto import (
    LogtoUsers,
    ManagementAccessRefused,
    RemovalFailed,
    SignInServiceUnavailable,
)
from app.db import insert_into
from app.domain.skill_graph import skill_name_key
from app.kept_usage import Fingerprints, forget_ended_months, release
from app.models import (
    Account,
    AccountDeletion,
    AssistantApproval,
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
OTHER_ISSUER = (
    "%s deleted account(s) belong to another OIDC_ISSUER than the configured one: the app never"
    " deletes them there. Delete them by hand, or set the issuer back."
)
ACCESS_REFUSED = (
    "The sign-in service refuses LOGTO_MANAGEMENT_APP_ID, its secret or its role: accounts deleted"
    " here stay there until that is mended"
)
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
_OF_DEVELOPER = (DomainExperience, CustomSkill, WebSession, AssistantApproval, Account)
_NAME_A_SKILL = (ProfileSkill, RoadmapTarget, GapAdjustment, EvidenceSubmission, Step, PathChange)


def delete_developer(
    session: Session, developer_id: int, fingerprints: Fingerprints | None, *, now: datetime
) -> None:
    """Delete the developer and all they own, together or not at all. With an account it also
    leaves the deletion record, and this month's AI use under a fingerprint of the email it was
    made with; `fingerprints` is None in local mode, which keeps nothing. Nothing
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
) -> bool:
    """Repeat a deletion after a restored backup may have brought the person back, here and
    at the sign-in service. Whether they were back here."""
    developer_id = session.exec(
        select(Account.developer_id).where(Account.issuer == issuer, Account.subject == subject)
    ).first()
    if developer_id is not None:
        delete_developer(session, developer_id, fingerprints, now=now)
    _record(session, issuer, subject, requested_at=requested_at, now=now)
    session.commit()
    return developer_id is not None


def _delete(
    session: Session, developer_id: int, fingerprints: Fingerprints | None, now: datetime
) -> None:
    """Requests of the developer may be writing. On Postgres the locks make this wait for
    those that have begun, and those that come later find their developer gone (a foreign key
    refuses the row). In the order of a sign-in (account, developer) and of the other writers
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
    _delete_from(session, ProfileSkill, col(ProfileSkill.developer_id) == developer_id)
    _free_custom_skills(session, developer_id)
    for table in _OF_DEVELOPER:
        _delete_from(session, table, col(table.developer_id) == developer_id)
    _delete_from(session, Developer, col(Developer.id) == developer_id)


def _free_custom_skills(session: Session, developer_id: int) -> None:
    """Make sure that nothing names the developer's custom skills any more, once their own rows
    are gone. Nothing should: only a damaged database has other rows that do, and the foreign
    keys would then refuse the deletion for ever. A row that belongs to nobody, its roadmap or
    path version being gone, is deleted. A row of another developer stays, so the skill it names
    must stay too: they get it, without the name that the deleted developer gave it."""
    skills = session.exec(
        select(CustomSkill.id).where(CustomSkill.developer_id == developer_id)
    ).all()
    heirs: dict[int, int] = {}
    for table in _NAME_A_SKILL:
        named = select(col(table.id), col(table.custom_skill_id), col(Developer.id))
        if issubclass(table, ProfileSkill):
            owned = named.outerjoin(Developer, col(Developer.id) == col(table.developer_id))
        else:
            if issubclass(table, Step | PathChange):
                version = col(PathVersion.id) == col(table.path_version_id)
                named = named.outerjoin(PathVersion, version)
                roadmap_id = col(PathVersion.roadmap_id)
            else:
                roadmap_id = col(table.roadmap_id)
            owned = named.outerjoin(Roadmap, col(Roadmap.id) == roadmap_id).outerjoin(
                Developer, col(Developer.id) == col(Roadmap.developer_id)
            )
        rows = session.exec(owned.where(col(table.custom_skill_id).in_(skills))).all()
        _delete_from(session, table, col(table.id).in_([row for row, _, to in rows if to is None]))
        heirs |= {skill_id: to for _, skill_id, to in rows if skill_id and to}
    for skill_id, heir in heirs.items():
        name = _free_name(session, heir, f"Unknown skill {skill_id}")
        session.exec(
            sa.update(CustomSkill)
            .where(col(CustomSkill.id) == skill_id)
            .values(developer_id=heir, name=name, name_key=skill_name_key(name))
            .execution_options(synchronize_session=False)
        )


def _free_name(session: Session, developer_id: int, name: str) -> str:
    """The name, with a number if the developer has a custom skill of that name already."""
    keys = select(CustomSkill.name_key).where(CustomSkill.developer_id == developer_id)
    taken = set(session.exec(keys))
    names = itertools.chain([name], (f"{name} ({number})" for number in itertools.count(2)))
    return next(free for free in names if skill_name_key(free) not in taken)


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
        self._access_is_known = False

    async def attempt(self, issuer: str, subject: str) -> bool:
        """Delete the person there now: whether they are gone. If not, `run` goes on. Someone
        of another issuer is never asked about here: the same ID may be somebody else's."""
        if issuer != self._users.issuer:
            logger.error(OTHER_ISSUER, 1)
            return False
        attempts = await run_in_threadpool(self._claim, issuer, subject)
        if attempts is None:
            return await run_in_threadpool(self._is_done, issuer, subject)
        try:
            await self._users.delete(subject)
        except RemovalFailed as error:
            return await run_in_threadpool(self._failed, issuer, subject, attempts, error)
        await run_in_threadpool(self._done, issuer, subject)
        return True

    async def end_grants(
        self, issuer: str, subject: str, client_id: str, *, until: datetime
    ) -> None:
        """End what the person allowed this client there up to `until`, or `RemovalFailed`. Unlike
        a deletion it is not tried again. Someone of another issuer is never asked about."""
        if issuer == self._users.issuer:
            await self._users.end_grants(subject, client_id, until=until)

    async def run(self) -> None:
        """Do whatever is due, for as long as the app runs, whatever goes wrong once."""
        first = (self._report_other_issuers,)
        while True:
            for work in (*first, self.forget_ended_months, self._check_access, self.attempt_due):
                try:
                    await work()
                except Exception as error:
                    logger.error("Deletions: %s failed (%s)", work.__name__, type(error).__name__)
            first = ()
            await asyncio.sleep(LOOK_EVERY_SECONDS)

    async def _check_access(self) -> None:
        """Say soon after the start, not at the first deletion, when the service would refuse
        them. It may be down now: then ask again at the next look."""
        if self._access_is_known:
            return
        try:
            await self._users.check_access()
        except ManagementAccessRefused:
            logger.error(ACCESS_REFUSED)
        except SignInServiceUnavailable:
            return
        self._access_is_known = True

    async def _report_other_issuers(self) -> None:
        if count := await run_in_threadpool(self._of_other_issuers):
            logger.error(OTHER_ISSUER, count)

    def _of_other_issuers(self) -> int:
        with Session(self._engine) as session:
            return session.exec(
                select(sa.func.count())
                .select_from(AccountDeletion)
                .where(
                    AccountDeletion.issuer != self._users.issuer,
                    col(AccountDeletion.sign_in_removed_at).is_(None),
                )
            ).one()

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
        # Only the operator can mend a refused access: waiting does not.
        urgent = late or isinstance(error, ManagementAccessRefused)
        logger.log(
            logging.ERROR if urgent else logging.WARNING,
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
