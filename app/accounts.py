"""Accounts and web sessions of the hosted site (#260, ADR 0006): who a browser is signed in as.

    raw = sign_in(session, person, now=now)  # AccountRefused: no account for this person
    developer = signed_in_developer(session, raw, now=now)  # None: not signed in
    sign_out(session, raw)

`raw` is the random value of one session. Only the browser's cookie has it: the database keeps
its SHA-256, and neither is ever logged.
"""

import hashlib
import secrets
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from email_validator import EmailNotValidError, validate_email
from sqlalchemy import ColumnElement, delete, update
from sqlalchemy.exc import IntegrityError
from sqlmodel import Session, col, or_, select
from sqlmodel.sql.expression import SelectOfScalar

from app.domain.email_domains import is_temporary_email
from app.domain.profile import MAX_DISPLAY_NAME
from app.models import Account, Developer, WebSession

IDLE_LIFETIME = timedelta(days=14)
LONGEST_LIFETIME = timedelta(days=30)
TOUCH_EVERY = timedelta(days=1)
"""How far `last_used_at` and `last_active_at` may be behind, so that few requests write."""
MAX_SUBJECT = 255  # OpenID Connect Core 2


@dataclass(frozen=True, slots=True)
class Person:
    """Who the sign-in service says has just signed in. Kept out of logs: it names someone."""

    issuer: str
    subject: str = field(repr=False)
    email: str | None = field(repr=False)
    email_verified: bool
    name: str | None = field(repr=False)


class AccountRefused(Exception):
    """Waystack opens no account for this person."""


class NoVerifiedEmail(AccountRefused):
    """The sign-in service knows no verified email of theirs."""


class TemporaryEmail(AccountRefused):
    """Their email is a throwaway one."""


def sign_in(session: Session, person: Person, *, now: datetime, previous: str | None = None) -> str:
    """Open a new session for the person and return its random value. Their first sign-in makes
    the developer and the account, together or not at all. `previous`, the session this browser
    had before, ends."""
    email = _verified_email(person)
    developer_id = _known(session, person, email, now)
    if developer_id is None:
        try:
            developer_id = _create(session, person, email, now)
        except IntegrityError:  # another first sign-in of theirs was quicker
            session.rollback()
            developer_id = _known(session, person, email, now)
            if developer_id is None:
                raise
    _end(session, col(WebSession.token_hash).in_(_ended(now)))
    if previous is not None:
        _end(session, col(WebSession.token_hash) == _hash(previous))
    raw = secrets.token_urlsafe(32)
    session.add(
        WebSession(
            token_hash=_hash(raw),
            developer_id=developer_id,
            created_at=now,
            last_used_at=now,
            expires_at=now + LONGEST_LIFETIME,
        )
    )
    session.commit()
    return raw


def signed_in_developer(session: Session, raw: str, *, now: datetime) -> Developer | None:
    """The developer whose session has this value, unless it has ended."""
    found = session.exec(
        select(WebSession, Account, Developer)
        .join(Account, col(Account.developer_id) == col(WebSession.developer_id))
        .join(Developer, col(Developer.id) == col(WebSession.developer_id))
        .where(WebSession.token_hash == _hash(raw))
    ).first()
    if found is None:
        return None
    web_session, account, developer = found
    if now >= web_session.expires_at or now - web_session.last_used_at >= IDLE_LIFETIME:
        return None  # the next sign-in, whoever's, deletes the row
    long_ago = now - TOUCH_EVERY
    if web_session.last_used_at <= long_ago or account.last_active_at <= long_ago:
        # Conditions of their own: another request may have been quicker. The account first, as
        # in `sign_in`: the other order could make the two wait for each other.
        session.exec(
            update(Account)
            .where(
                col(Account.developer_id) == account.developer_id,
                col(Account.last_active_at) <= long_ago,
            )
            .values(last_active_at=now)
        )
        session.exec(
            update(WebSession)
            .where(
                col(WebSession.token_hash) == web_session.token_hash,
                col(WebSession.last_used_at) <= long_ago,
            )
            .values(last_used_at=now)
        )
        session.commit()
        session.refresh(developer)
    return developer


def sign_out(session: Session, raw: str) -> None:
    """End the session: its value opens nothing from now on."""
    _end(session, col(WebSession.token_hash) == _hash(raw))
    session.commit()


def _end(session: Session, which: ColumnElement[bool]) -> None:
    session.exec(delete(WebSession).where(which))


def _ended(now: datetime) -> SelectOfScalar[str]:
    """The sessions that open nothing any more, but the ones another sign-in is deleting."""
    return (
        select(WebSession.token_hash)
        .where(
            or_(
                col(WebSession.expires_at) <= now,
                col(WebSession.last_used_at) <= now - IDLE_LIFETIME,
            )
        )
        .with_for_update(skip_locked=True)
    )


def _hash(raw: str) -> str:
    # No salt and no slow hash: the value is 256 random bits, not something a person chose.
    return hashlib.sha256(raw.encode()).hexdigest()


def _verified_email(person: Person) -> str:
    """Their email as stored, or `NoVerifiedEmail`."""
    if person.email is None or not person.email_verified:
        raise NoVerifiedEmail
    try:
        return validate_email(person.email, check_deliverability=False).normalized
    except EmailNotValidError:
        raise NoVerifiedEmail from None  # the error quotes the address


def _known(session: Session, person: Person, email: str, now: datetime) -> int | None:
    """Note this sign-in on the person's account; None if they have none."""
    account = session.exec(
        select(Account)
        .where(Account.issuer == person.issuer, Account.subject == person.subject)
        .with_for_update()
    ).first()
    if account is None:
        return None
    if account.email != email:
        # Only a new address is refused: the list grows, and must not shut anyone out of the
        # data they already have here.
        if is_temporary_email(email):
            raise TemporaryEmail
        account.email = email
        account.email_verified_at = now
    account.last_sign_in_at = account.last_active_at = now
    session.add(account)
    return account.developer_id


def _create(session: Session, person: Person, email: str, now: datetime) -> int:
    """The person's new developer and account, not committed yet."""
    if is_temporary_email(email):
        raise TemporaryEmail
    developer = Developer(display_name=_display_name(person, email))
    session.add(developer)
    session.flush()
    assert developer.id is not None  # given by the flush
    session.add(
        Account(
            developer_id=developer.id,
            issuer=person.issuer,
            subject=person.subject,
            email=email,
            email_verified_at=now,
            created_at=now,
            last_sign_in_at=now,
            last_active_at=now,
        )
    )
    session.flush()  # the unique key speaks here
    return developer.id


def _display_name(person: Person, email: str) -> str:
    """Their name at the sign-in service in one printable line, else the start of the email."""
    printable = "".join(c if c.isprintable() else " " for c in person.name or "")
    name = " ".join(printable.split()) or email.partition("@")[0]
    return name[:MAX_DISPLAY_NAME].strip()
