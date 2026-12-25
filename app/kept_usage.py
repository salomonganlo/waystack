"""The AI use of someone who deleted their account, until the month ends (#262, D61).

    release(session, developer_id, email, fingerprints, now=now)  # in the deletion
    take_back(session, developer_id, email, fingerprints, now=now)  # in every sign-in
    forget_ended_months(session, now=now)  # by the app, all the time

Signing up again must not give a new AI allowance. So this month's calls of a deleted account
carry a keyed fingerprint of its email, which is personal data still: it is in no log and in no
error, and nothing links it to the account it came from. A sign-in with the same email takes
the calls back. A fingerprint only ever stands on calls of the month of the deletion, so it is
due for removal once its call is of an earlier month.
"""

import hashlib
import hmac
from dataclasses import dataclass, field
from datetime import datetime
from typing import Self

from sqlalchemy import ColumnElement, func, update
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


def release(
    session: Session,
    developer_id: int,
    email: str | None,
    fingerprints: Fingerprints | None,
    *,
    now: datetime,
) -> None:
    """Take the developer off their calls, which stay in the site's totals. This month's go
    to whoever has the email next: another account that has it already, or its fingerprint.
    Without an email or `fingerprints` (local mode) nothing is kept of whose they were."""
    own = col(LedgerEntry.developer_id) == developer_id
    if email is not None and fingerprints is not None:
        heir = session.exec(
            select(Account.developer_id)
            .where(func.lower(Account.email) == email.lower(), Account.developer_id != developer_id)
            .order_by(col(Account.developer_id))
        ).first()
        kept = None if heir is not None else fingerprints.of(email)
        session.exec(
            update(LedgerEntry)
            .where(own, _this_month(now))
            .values(developer_id=heir, email_fingerprint=kept)
            .execution_options(synchronize_session=False)
        )
    session.exec(
        update(LedgerEntry)
        .where(own)
        .values(developer_id=None)
        .execution_options(synchronize_session=False)
    )


def take_back(
    session: Session, developer_id: int, email: str, fingerprints: Fingerprints, *, now: datetime
) -> None:
    """Give the developer this month's calls of a deleted account with their email."""
    lock_email(session, email, fingerprints)
    session.exec(
        update(LedgerEntry)
        .where(col(LedgerEntry.email_fingerprint) == fingerprints.of(email), _this_month(now))
        .values(developer_id=developer_id, email_fingerprint=None)
        .execution_options(synchronize_session=False)
    )


def lock_email(session: Session, email: str, fingerprints: Fingerprints) -> None:
    """Until the commit, no other deletion or sign-in with this email goes on: the later of
    the two sees what the earlier one did. SQLite has one writer at a time anyway."""
    if session.get_bind().dialect.name == "postgresql":
        key = int.from_bytes(bytes.fromhex(fingerprints.of(email))[:8], signed=True)
        session.exec(select(func.pg_advisory_xact_lock(key)))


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
