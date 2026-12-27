"""The assistants a developer connected on the hosted site (#303, ADR 0007): who may still call.

    allowed = admit(session, caller, now=now)  # each call; it also notes the use
    connected_assistants(session, developer_id)
    removed = remove_assistant(session, developer_id, assistant_id, now=now)  # None: not theirs

Waystack decides alone: a removed assistant is refused although its token is valid, whether or not
the sign-in service has heard of it.
"""

import re
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from itertools import groupby
from typing import cast

import httpx
from sqlalchemy import and_, update
from sqlmodel import Session, col, select

from app.db import insert_into
from app.models import Account, AssistantApproval, Developer

TOUCH_EVERY = timedelta(hours=1)
"""How far `last_used_at` may be behind, so that few calls write."""
MAX_NAME = 100
UNKNOWN_NAME = "Unknown assistant"
SITE = re.compile(r"[a-z0-9]([a-z0-9.-]*[a-z0-9])?")
REGISTERED_ID = re.compile(r"[A-Za-z0-9_-]+")
"""An application registered by hand in the sign-in service: it has no address."""


@dataclass(frozen=True, slots=True)
class Caller:
    """What a verified access token says of who calls."""

    issuer: str
    subject: str = field(repr=False)
    client_id: str
    grant_id: str = field(repr=False)
    issued_at: datetime
    is_first: bool  # its approval has just brought the token; False if refreshed, or not known


@dataclass(frozen=True, slots=True)
class ConnectedAssistant:
    """One assistant, however often the developer connected it."""

    id: int  # of its oldest approval
    client_id: str
    first_used_at: datetime
    last_used_at: datetime

    @property
    def name(self) -> str:
        return assistant_name(self.client_id)


@dataclass(frozen=True, slots=True)
class Removal:
    """The access that the developer has just ended."""

    client_id: str
    ended: bool  # False when it had ended before
    connected_again: bool  # it had ended before, and the assistant has access by a later approval
    at: datetime


def assistant_name(client_id: str) -> str:
    """The site an assistant belongs to. The sign-in service has read the assistant's description
    there, so no other assistant can take the name, unlike one it gives itself. An ID that could be
    read as another site than it is gets no name of its own."""
    if REGISTERED_ID.fullmatch(client_id):
        return _shortened(client_id)
    try:
        address = httpx.URL(client_id)
        # As the network spells it, so that look-alike letters show.
        site = address.raw_host.decode("ascii")
    except (httpx.InvalidURL, UnicodeError):
        return UNKNOWN_NAME
    # Browsers read a backslash as a slash, `httpx` does not: which site it is, is not clear.
    if address.scheme != "https" or "\\" in client_id or not SITE.fullmatch(site):
        return UNKNOWN_NAME
    return _shortened(site)


def _shortened(name: str) -> str:
    """Without the start of a long one: the end of a site says whose it is."""
    return name if len(name) <= MAX_NAME else f"...{name[3 - MAX_NAME :]}"


def admit(session: Session, caller: Caller, *, now: datetime) -> bool:
    """Whether the developer has not removed this assistant, or has let it in again since. Someone
    without an account that an assistant can use is let through: the tool says what to do. While
    their email is refused, approvals are noted all the same, so that a removal ends them."""
    found = session.exec(
        select(Account.developer_id, AssistantApproval)
        .outerjoin(
            AssistantApproval,
            and_(
                col(AssistantApproval.developer_id) == col(Account.developer_id),
                col(AssistantApproval.grant_id) == caller.grant_id,
            ),
        )
        .where(Account.issuer == caller.issuer, Account.subject == caller.subject)
    ).first()
    if found is None:
        return True
    developer_id, joined = found
    approval = cast(AssistantApproval | None, joined)  # an outer join
    if approval is None:
        return _first_use(session, developer_id, caller, now)
    if approval.removed_at is not None:
        return False
    if approval.last_used_at <= now - TOUCH_EVERY:
        session.exec(
            update(AssistantApproval)
            .where(
                col(AssistantApproval.id) == approval.id,
                # Another call may have been quicker.
                col(AssistantApproval.last_used_at) <= now - TOUCH_EVERY,
            )
            .values(last_used_at=now)
        )
        session.commit()
    return True


def _first_use(session: Session, developer_id: int, caller: Caller, now: datetime) -> bool:
    """Note an approval that is new here. Once the developer has removed the assistant, only a first
    token made since shows that they let it in again. Any other may come from an approval of before:
    that one is noted as removed, so that its later tokens are refused too."""
    if not _lock(session, developer_id):
        return True  # deleted meanwhile
    of_client = (
        col(AssistantApproval.developer_id) == developer_id,
        col(AssistantApproval.client_id) == caller.client_id,
    )
    last_removed_at = session.exec(
        select(AssistantApproval.removed_at)
        .where(*of_client, col(AssistantApproval.removed_at).is_not(None))
        .order_by(col(AssistantApproval.removed_at).desc())
    ).first()
    is_new = last_removed_at is None or (caller.is_first and caller.issued_at > last_removed_at)
    session.exec(
        insert_into(session, AssistantApproval)
        .values(
            developer_id=developer_id,
            client_id=caller.client_id,
            grant_id=caller.grant_id,
            first_used_at=now,
            last_used_at=now,
            removed_at=None if is_new else last_removed_at,
        )
        .on_conflict_do_nothing(index_elements=["developer_id", "grant_id"])
    )
    session.commit()
    # Read again: another first call may have been quicker, and a removal right after it.
    stored = session.exec(
        select(AssistantApproval.id).where(
            AssistantApproval.developer_id == developer_id,
            AssistantApproval.grant_id == caller.grant_id,
            col(AssistantApproval.removed_at).is_(None),
        )
    ).first()
    return stored is not None


def connected_assistants(session: Session, developer_id: int) -> list[ConnectedAssistant]:
    """The developer's assistants that still have access, the last used one first."""
    approvals = session.exec(
        select(AssistantApproval)
        .where(
            AssistantApproval.developer_id == developer_id,
            col(AssistantApproval.removed_at).is_(None),
        )
        .order_by(col(AssistantApproval.client_id), col(AssistantApproval.id))
    )
    by_client = groupby(approvals, key=lambda approval: approval.client_id)
    assistants = [_together(client_id, rows) for client_id, rows in by_client]
    return sorted(assistants, key=lambda assistant: assistant.last_used_at, reverse=True)


def _together(client_id: str, approvals: Iterable[AssistantApproval]) -> ConnectedAssistant:
    rows = list(approvals)
    assert rows[0].id is not None  # a stored approval
    return ConnectedAssistant(
        id=rows[0].id,
        client_id=client_id,
        first_used_at=min(row.first_used_at for row in rows),
        last_used_at=max(row.last_used_at for row in rows),
    )


def remove_assistant(
    session: Session, developer_id: int, assistant_id: int, *, now: datetime
) -> Removal | None:
    """End all access of the assistant that has this ID, from its next call on; None when the
    developer has no such assistant. An ID whose access has ended already ends nothing more: the
    developer may have connected the assistant again since."""
    if not _lock(session, developer_id):
        return None
    approval = session.exec(
        select(AssistantApproval).where(
            AssistantApproval.id == assistant_id, AssistantApproval.developer_id == developer_id
        )
    ).first()
    if approval is None:
        return None
    ended = approval.removed_at is None
    connected_again = not ended and any(
        assistant.client_id == approval.client_id
        for assistant in connected_assistants(session, developer_id)
    )
    removal = Removal(approval.client_id, ended, connected_again, at=now)
    if removal.ended:
        session.exec(
            update(AssistantApproval)
            .where(
                col(AssistantApproval.developer_id) == developer_id,
                col(AssistantApproval.client_id) == removal.client_id,
                col(AssistantApproval.removed_at).is_(None),
            )
            .values(removed_at=now)
        )
    session.commit()
    return removal


def _lock(session: Session, developer_id: int) -> bool:
    """Make first calls and removals of one developer wait for each other, until the transaction
    ends; False when they are deleted. An UPDATE that changes nothing: on SQLite it locks out
    every other writer, where a SELECT would lock nothing."""
    session.rollback()  # what was read may have changed since
    locked = session.exec(
        update(Developer)
        .where(col(Developer.id) == developer_id)
        .values(display_name=Developer.display_name)
        .execution_options(synchronize_session=False)
    )
    return locked.rowcount == 1
