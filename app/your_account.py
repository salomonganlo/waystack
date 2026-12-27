"""What the "Your account" page and the JSON API share: deleting the person who asks (#262)."""

import logging
from datetime import datetime

from fastapi import Request
from sqlmodel import Session

from app.account_deletion import SignInRemovals, delete_developer
from app.assistants import Removal
from app.kept_usage import Fingerprints
from app.web import AccountHolder

logger = logging.getLogger(__name__)

CONFIRMATION = "delete everything"
"""What someone types to delete their data."""
WRONG_CONFIRMATION = f'To delete everything, type "{CONFIRMATION}" in the field.'
PROOF_NEEDED = "Sign in again first, so that nobody else at your computer can delete your account."


def is_confirmed(typed: str) -> bool:
    return " ".join(typed.split()).casefold() == CONFIRMATION


def needs_new_proof(holder: AccountHolder, now: datetime) -> bool:
    """Whether they must first show the sign-in service again who they are; never in local
    mode, where nobody signs in."""
    return holder.signed_in is not None and not holder.signed_in.has_just_proved_it(now)


type Person = tuple[str, str]
"""Someone's issuer and subject at the sign-in service."""


def delete_here(
    session: Session, holder: AccountHolder, fingerprints: Fingerprints | None, now: datetime
) -> Person | None:
    """Delete everything of theirs in Waystack. Who is still to be deleted at the sign-in
    service; None in local mode."""
    account = holder.signed_in.account if holder.signed_in else None
    person = (account.issuer, account.subject) if account else None
    assert holder.developer.id is not None  # a stored developer
    delete_developer(session, holder.developer.id, fingerprints, now=now)
    return person


async def delete_at_sign_in(removals: SignInRemovals, person: Person) -> bool:
    """Delete the person at the sign-in service too. False when it still has them: the app
    goes on trying."""
    try:
        return await removals.attempt(*person)
    except Exception as error:  # their data is gone, and the record has the rest tried again
        logger.error("A first removal at the sign-in service failed (%s)", type(error).__name__)
        return False


async def end_grants_at_sign_in(removals: SignInRemovals, person: Person, removal: Removal) -> None:
    """Tell the sign-in service that the assistant's access has ended, once: it then gives it no
    more tokens. Waystack refuses those anyway, so a failure is only logged."""
    try:
        await removals.end_grants(*person, removal.client_id, until=removal.at)
    except Exception as error:
        logger.warning(
            "The sign-in service was not told of a removed assistant (%s)", type(error).__name__
        )


def get_sign_in_removals(request: Request) -> SignInRemovals:
    """What deletes people at the sign-in service; hosted mode only."""
    return request.app.state.sign_in_removals
