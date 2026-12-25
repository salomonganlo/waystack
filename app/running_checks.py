"""One market check or product needs ranking of a roadmap at a time (#261, D58): a reload or a
second tab during one waits for its result instead of paying for the same question again.

A request claims the check before its paid calls, as an enrichment claims its path version,
and ends the claim once the answer is stored. A claim ends by itself after the lease: a
request that died blocks nothing for longer.
"""

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from enum import Enum, auto
from hashlib import sha256
from uuid import UUID, uuid4

import sqlalchemy as sa
from fastapi.concurrency import run_in_threadpool
from sqlmodel import Session, col, update

from app.agent.market import MarketBrief
from app.agent.product_needs import NeedsBrief
from app.db import insert_into
from app.models import CheckKind, RunningCheck

CHECK_AGAIN_SECONDS = 0.5  # while another request is at it


@dataclass(frozen=True, slots=True)
class Claimed[B]:
    """This request makes the check that `brief` asks for."""

    brief: B
    id: UUID


class Elsewhere(Enum):
    """Another request makes or made the same check."""

    RUNNING = auto()
    ANSWERED = auto()  # after this request came in: its result is this one's too


def claim_check[B: MarketBrief | NeedsBrief](
    session: Session, roadmap_id: int, brief: B, since: datetime, lease: timedelta
) -> Claimed[B] | Elsewhere:
    """Claim the check for this request, which came in at `since`. One statement decides, so of
    requests at the same time one gets it; a check of another question replaces the claim."""
    kind, question = _question(brief)
    now, claim_id = datetime.now(UTC), uuid4()
    taken = {
        "question": question,
        "claim_id": claim_id,
        "claimed_until": now + lease,
        "answered_at": None,
    }
    answered_at = col(RunningCheck.answered_at)
    claimed = session.exec(
        insert_into(session, RunningCheck)
        .values(roadmap_id=roadmap_id, kind=kind, **taken)
        .on_conflict_do_update(
            index_elements=["roadmap_id", "kind"],
            set_=taken,
            where=sa.or_(
                col(RunningCheck.question) != question,
                sa.and_(
                    col(RunningCheck.claimed_until) <= now,
                    sa.or_(answered_at.is_(None), answered_at < since),
                ),
            ),
        )
        .returning(col(RunningCheck.claim_id))  # the driver of Postgres counts no rows here
    ).first()
    session.commit()
    if claimed is not None:
        return Claimed(brief, claim_id)
    other = session.get(RunningCheck, (roadmap_id, kind))
    if other and other.question == question and other.answered_at and other.answered_at >= since:
        return Elsewhere.ANSWERED
    return Elsewhere.RUNNING


def end_check(session: Session, claim_id: UUID, *, answered: bool) -> None:
    """End the claim once the result is stored, or without one: a waiting request then makes
    the check itself. Nothing when another request has taken the check meanwhile."""
    now = datetime.now(UTC)
    session.exec(
        update(RunningCheck)
        .where(col(RunningCheck.claim_id) == claim_id)
        .values(claimed_until=now, answered_at=now if answered else None)
        .execution_options(synchronize_session=False)
    )
    session.commit()


async def claimed_or_answered[B](
    claim: Callable[[datetime], Claimed[B] | Elsewhere | None],
    wait_seconds: float,
    is_disconnected: Callable[[], Awaitable[bool]],
) -> Claimed[B] | None:
    """The check this request is to make; None when there is none to make, or when another
    request answered the same one: what is stored is the result. `claim` is asked in a thread,
    again and again while another request is at it, for as long as its AI calls can last."""
    since = datetime.now(UTC)
    clock = asyncio.get_running_loop()
    give_up = clock.time() + wait_seconds
    while (claimed := await run_in_threadpool(claim, since)) is Elsewhere.RUNNING:
        if clock.time() >= give_up or await is_disconnected():
            return None
        await asyncio.sleep(CHECK_AGAIN_SECONDS)
    return claimed if isinstance(claimed, Claimed) else None


def _question(brief: MarketBrief | NeedsBrief) -> tuple[CheckKind, str]:
    """What makes two checks the same, as a digest: the table keeps no text of a developer."""
    match brief:
        case MarketBrief():
            kind = CheckKind.MARKET
            asked = (
                brief.role,
                brief.target_domain,
                brief.experience_domain,
                brief.minimum,
                brief.companies,
            )
        case NeedsBrief():
            kind = CheckKind.PRODUCT_NEEDS
            asked = (brief.description, brief.follow_ups, brief.targets)
    return kind, sha256(repr(asked).encode()).hexdigest()
