"""An AI allowance belongs to an email address, until the month ends (#262, D61).

    note_email(session, developer_id, email, fingerprints, now=now)  # before the email changes
    release(session, developer_id, email, fingerprints, now=now)  # in the deletion
    counted_for(session, developer_id)  # the calls that a limit adds up
    forget_ended_months(session, now=now)  # by the app, all the time

Neither signing up again after a deletion nor changing the email must give a new AI allowance.
A call without a fingerprint was made with the email its developer's account has now. Before that
email changes or the account goes, this month's calls get a keyed fingerprint of it, which is
personal data still: it is in no log and in no error. Whoever has the address next starts with
that use, as a sum: the calls are never theirs, so no page or download shows them. A fingerprint
only ever stands on calls of the month it was set in, so it is due for removal once its call is of
an earlier month.
"""

import hashlib
import hmac
from dataclasses import dataclass, field
from datetime import datetime
from typing import Self

from sqlalchemy import ColumnElement, and_, or_, update
from sqlmodel import Session, col, select

from app.domain.budget import Period
from app.models import Account, LedgerEntry

_LABEL = b"waystack: email fingerprint of the AI allowance, v1"


@dataclass(frozen=True, slots=True)
class Fingerprints:
    """Makes the fingerprint of an email, with a key of its own."""

    _key: bytes = field(repr=False)

    @classmethod
    def from_secret(cls, session_secret: str) -> Self:
        """The key comes from the secret that signs the session cookies, through a label that
        nothing else uses: neither use says anything about the other. A changed secret makes
        this month's fingerprints match nobody any more."""
        return cls(hmac.digest(session_secret.encode(), _LABEL, hashlib.sha256))

    def of(self, email: str) -> str:
        """The fingerprint of an email in lower case: accounts keep the capital letters before
        the @, but other ones must not be enough for a new allowance."""
        return hmac.new(self._key, email.lower().encode(), hashlib.sha256).hexdigest()


def note_email(
    session: Session, developer_id: int, email: str, fingerprints: Fingerprints, *, now: datetime
) -> None:
    """Mark the developer's calls of this month that have no fingerprint yet with the one of
    `email`, the address they were made with, before the account gets another one or goes. The
    caller holds the lock on the developer's row, so that no call can begin meanwhile."""
    session.exec(
        update(LedgerEntry)
        .where(
            col(LedgerEntry.developer_id) == developer_id,
            col(LedgerEntry.email_fingerprint).is_(None),
            _this_month(now),
        )
        .values(email_fingerprint=fingerprints.of(email))
        .execution_options(synchronize_session=False)
    )


def release(
    session: Session,
    developer_id: int,
    email: str | None,
    fingerprints: Fingerprints | None,
    *,
    now: datetime,
) -> None:
    """Take the developer off their calls, which stay in the site's totals, and this month's
    under the email they were made with. Without an email or `fingerprints` (local mode)
    nothing is kept of whose they were."""
    if email is not None and fingerprints is not None:
        note_email(session, developer_id, email, fingerprints, now=now)
    session.exec(
        update(LedgerEntry)
        .where(col(LedgerEntry.developer_id) == developer_id)
        .values(developer_id=None)
        .execution_options(synchronize_session=False)
    )


def counted_for(session: Session, developer_id: int) -> ColumnElement[bool]:
    """The calls that count for the developer's allowance: their own, and every other one made
    with their email of now, by a deleted account or by one that had the address before."""
    own = col(LedgerEntry.developer_id) == developer_id
    fingerprint = col(LedgerEntry.email_fingerprint)
    address = session.exec(
        select(Account.email_fingerprint).where(Account.developer_id == developer_id)
    ).first()
    if address is None:  # local mode
        return own
    # An account whose person changed the email, but has not signed in since, still has it here.
    holders = select(Account.developer_id).where(Account.email_fingerprint == address)
    made_by_holders = and_(fingerprint.is_(None), col(LedgerEntry.developer_id).in_(holders))
    return or_(own, fingerprint == address, made_by_holders)


def forget_ended_months(session: Session, *, now: datetime) -> None:
    """Remove the fingerprints of every month that is over, and commit."""
    session.exec(
        update(LedgerEntry)
        .where(col(LedgerEntry.email_fingerprint).is_not(None), ~_this_month(now))
        .values(email_fingerprint=None)
        .execution_options(synchronize_session=False)
    )
    session.commit()


def _this_month(now: datetime) -> ColumnElement[bool]:
    return col(LedgerEntry.reserved_at) >= Period.MONTH.start(now)
