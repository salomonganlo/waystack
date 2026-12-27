"""Accounts and web sessions of the hosted site (#260, ADR 0006): who a browser is signed in as.

    raw = sign_in(session, person, fingerprints, now=now)  # AccountRefused: none for them
    developer = signed_in_developer(session, raw, now=now)  # None: not signed in
    sign_out(session, raw)
    developer = connected_developer(session, issuer, subject, now=now)  # of an access token
    sign_out_everywhere(session, developer)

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
from app.kept_usage import Fingerprints, note_email
from app.models import Account, AccountDeletion, Developer, EmailRefusal, WebSession

IDLE_LIFETIME = timedelta(days=14)
LONGEST_LIFETIME = timedelta(days=30)
TOUCH_EVERY = timedelta(days=1)
"""How far `last_used_at` and `last_active_at` may be behind, so that few requests write."""
PROOF_LASTS = timedelta(minutes=10)
"""How long a new proof of who they are allows someone to delete their account."""
MAX_SUBJECT = 255  # OpenID Connect Core 2


@dataclass(frozen=True, slots=True)
class Person:
    """Who the sign-in service says has just signed in. Kept out of logs: it names someone."""

    issuer: str
    subject: str = field(repr=False)
    email: str | None = field(repr=False)
    email_verified: bool
    name: str | None = field(repr=False)
    proved_at: datetime | None = None  # when they answered who they are, if just asked again


class AccountRefused(Exception):
    """Waystack opens no account for this person."""


class NoVerifiedEmail(AccountRefused):
    """The sign-in service knows no verified email of theirs."""


class TemporaryEmail(AccountRefused):
    """Their email is a throwaway one."""


class AccountDeleted(AccountRefused):
    """This account was deleted (#262): the sign-in service still had it, or has just lost it."""


REFUSED = {
    EmailRefusal.NOT_VERIFIED: NoVerifiedEmail,
    EmailRefusal.TEMPORARY: TemporaryEmail,
}


@dataclass(frozen=True, slots=True)
class SignedIn:
    """Whom a web session belongs to."""

    developer: Developer
    account: Account
    web_session: WebSession

    @property
    def opens_everything(self) -> bool:
        """Else only "Your account", since a new account could not have their email of now."""
        return self.web_session.email_refusal is None

    def has_just_proved_it(self, now: datetime) -> bool:
        """Whether they showed the sign-in service who they are only a moment ago."""
        proved_at = self.web_session.proved_at
        return proved_at is not None and now - proved_at < PROOF_LASTS


def sign_in(
    session: Session,
    person: Person,
    fingerprints: Fingerprints,
    *,
    now: datetime,
    previous: str | None = None,
) -> str:
    """Open a new session for the person and return its random value. Their first sign-in makes
    the developer and the account, together or not at all. `previous`, the session this browser
    had before, ends.

    Someone who has an account keeps a way to their data whatever their email is now: when a new
    account could not have it, the session only opens "Your account" (#262)."""
    email, refusal = _email_of(person)
    account = _account_of(session, person)
    if account is None:
        if refusal is not None or email is None:
            raise REFUSED[refusal or EmailRefusal.NOT_VERIFIED]
        try:
            account = _create(session, person, email, now)
        except IntegrityError:  # another first sign-in of theirs was quicker
            session.rollback()
            account = _account_of(session, person)
            if account is None:
                raise
    if account.email == email:
        refusal = None  # the list of temporary emails grows, and must not shut anyone out
    elif refusal is None and email is not None:
        if fingerprints.of(email) != fingerprints.of(account.email):
            _leave_email(session, account, fingerprints, now)
        account.email = email
        account.email_verified_at = now
    # Each time: a changed SESSION_SECRET makes other ones.
    account.email_fingerprint = fingerprints.of(account.email)
    account.last_sign_in_at = account.last_active_at = now
    account.email_refusal = refusal  # for assistants, which have no web session
    session.add(account)
    session.flush()
    developer_id = account.developer_id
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
            proved_at=person.proved_at,
            email_refusal=refusal,
        )
    )
    session.commit()
    return raw


def signed_in_developer(session: Session, raw: str, *, now: datetime) -> Developer | None:
    """The developer whose session has this value, unless it has ended or only opens "Your
    account"."""
    found = signed_in(session, raw, now=now)
    return found.developer if found and found.opens_everything else None


def signed_in(session: Session, raw: str, *, now: datetime) -> SignedIn | None:
    """Whose session has this value, unless it has ended."""
    found = session.exec(
        select(WebSession, Account, Developer)
        .join(Account, col(Account.developer_id) == col(WebSession.developer_id))
        .join(Developer, col(Developer.id) == col(WebSession.developer_id))
        .where(WebSession.token_hash == _hash(raw))
    ).first()
    if found is None:
        return None
    web_session, account, developer = found
    account_id = account.developer_id
    if now >= web_session.expires_at or now - web_session.last_used_at >= IDLE_LIFETIME:
        return None  # the next sign-in, whoever's, deletes the row
    long_ago = now - TOUCH_EVERY
    if web_session.last_used_at <= long_ago or account.last_active_at <= long_ago:
        # Conditions of their own: another request may have been quicker. The account first, as
        # in `sign_in`: the other order could make the two wait for each other.
        _note_activity(session, account_id, now)
        session.exec(
            update(WebSession)
            .where(
                col(WebSession.token_hash) == web_session.token_hash,
                col(WebSession.last_used_at) <= long_ago,
            )
            .values(last_used_at=now)
        )
        session.commit()
        stored = [
            session.get(Developer, account_id, populate_existing=True),
            session.get(Account, account_id, populate_existing=True),
            session.get(WebSession, _hash(raw), populate_existing=True),
        ]
        if None in stored:
            return None  # deleted meanwhile
    return SignedIn(developer, account, web_session)


def connected_developer(
    session: Session, issuer: str, subject: str, *, now: datetime
) -> Developer | None:
    """The developer an assistant acts for, by whom its verified access token names. None without
    an account (one that was deleted, or was never opened on the website), and when the last
    sign-in brought an email that Waystack refuses: an assistant has no "Your account" page."""
    found = session.exec(
        select(Account, Developer)
        .join(Developer, col(Developer.id) == col(Account.developer_id))
        .where(Account.issuer == issuer, Account.subject == subject)
    ).first()
    if found is None or found[0].email_refusal is not None:
        return None
    account, developer = found
    if account.last_active_at <= now - TOUCH_EVERY:
        developer_id = account.developer_id
        _note_activity(session, developer_id, now)
        session.commit()
        # None: deleted meanwhile.
        return session.get(Developer, developer_id, populate_existing=True)
    return developer


def _note_activity(session: Session, developer_id: int, now: datetime) -> None:
    """Move `last_active_at` on, unless another request was quicker. The caller commits."""
    session.exec(
        update(Account)
        .where(
            col(Account.developer_id) == developer_id,
            col(Account.last_active_at) <= now - TOUCH_EVERY,
        )
        .values(last_active_at=now)
    )


def sign_out(session: Session, raw: str) -> None:
    """End the session: its value opens nothing from now on."""
    _end(session, col(WebSession.token_hash) == _hash(raw))
    session.commit()


def sign_out_everywhere(session: Session, developer: Developer) -> None:
    """End every session of the developer, this one included. The account is locked first, as in
    `sign_in`: a sign-in at the same moment is either ended too or a new one after this."""
    session.exec(
        select(Account.developer_id).where(Account.developer_id == developer.id).with_for_update()
    ).first()
    _end(session, col(WebSession.developer_id) == developer.id)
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


def _email_of(person: Person) -> tuple[str | None, EmailRefusal | None]:
    """Their verified email as stored, and why a new account could not have it, if so."""
    if person.email is None or not person.email_verified:
        return None, EmailRefusal.NOT_VERIFIED
    try:
        email = validate_email(person.email, check_deliverability=False).normalized
    except EmailNotValidError:
        return None, EmailRefusal.NOT_VERIFIED
    return email, EmailRefusal.TEMPORARY if is_temporary_email(email) else None


def _account_of(session: Session, person: Person) -> Account | None:
    """The person's account, if any, locked until the transaction ends."""
    return session.exec(
        select(Account)
        .where(Account.issuer == person.issuer, Account.subject == person.subject)
        .with_for_update()
    ).first()


def _leave_email(
    session: Session, account: Account, fingerprints: Fingerprints, now: datetime
) -> None:
    """The AI use with the account's email stays with that address (D61). The lock, in the order
    of a deletion, makes this wait for a call that is being written, and later ones wait for it."""
    developer_id = account.developer_id
    session.exec(select(Developer.id).where(Developer.id == developer_id).with_for_update()).one()
    note_email(session, developer_id, account.email, fingerprints, now=now)


def _create(session: Session, person: Person, email: str, now: datetime) -> Account:
    """The person's new developer and account, not committed yet."""
    developer = Developer(display_name=_display_name(person, email))
    session.add(developer)
    session.flush()
    assert developer.id is not None  # given by the flush
    account = Account(
        developer_id=developer.id,
        issuer=person.issuer,
        subject=person.subject,
        email=email,
        email_verified_at=now,
        created_at=now,
        last_sign_in_at=now,
        last_active_at=now,
    )
    session.add(account)
    session.flush()  # the unique key speaks here
    # Looked up only now: a deletion of this account cannot come in between any more.
    if session.get(AccountDeletion, (person.issuer, person.subject)) is not None:
        session.rollback()
        raise AccountDeleted
    return account


def _display_name(person: Person, email: str) -> str:
    """Their name at the sign-in service in one printable line, else the start of the email."""
    printable = "".join(c if c.isprintable() else " " for c in person.name or "")
    name = " ".join(printable.split()) or email.partition("@")[0]
    return name[:MAX_DISPLAY_NAME].strip()
