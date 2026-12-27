"""One market check, product needs ranking or evidence review of a roadmap at a time (#261, D58):
a reload or a second tab during a check or a ranking waits for its result instead of paying for
the same question again. A second review is refused (#314, D70): its evidence is another one.

A request claims the check before its paid calls, as an enrichment claims its path version,
and ends the claim once the answer is stored. A claim ends by itself after the lease: a
request that died blocks nothing for longer.
"""

import asyncio
import logging
from collections.abc import AsyncGenerator, Awaitable, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from typing import Any
from uuid import UUID, uuid4

import sqlalchemy as sa
from anyio import CancelScope
from fastapi.concurrency import run_in_threadpool
from sqlalchemy.exc import SQLAlchemyError
from sqlmodel import Session, col, update

from app.agent.market import MarketBrief
from app.agent.product_needs import NeedsBrief
from app.db import insert_into
from app.domain.evidence import Evidence
from app.llm.failures import AIFailure, AIResult
from app.models import CheckKind, RunningCheck

logger = logging.getLogger(__name__)

CHECK_AGAIN_SECONDS = 0.5  # while another request is at it


@dataclass(frozen=True, slots=True)
class Claimed[B]:
    """This request makes the check that `brief` asks for."""

    brief: B
    id: UUID


@dataclass(frozen=True, slots=True)
class Elsewhere:
    """Another request makes the same check, or answered it after this one came in: its result,
    and what a part of it fell back for, are this one's too."""

    answered: bool
    reason: str | None = None

    @property
    def result(self) -> AIResult[None]:
        """What this request says of the check it did not make."""
        reason = self.reason if self.answered else STILL_RUNNING
        return AIResult(None, AIFailure(reason, final=False) if reason else None)


RUNNING = Elsewhere(answered=False)
STILL_RUNNING = "another request is still at it; try again in a minute"


def claim_check[B: MarketBrief | NeedsBrief | Evidence](
    session: Session, roadmap_id: int, brief: B, since: datetime, lease: timedelta
) -> Claimed[B] | Elsewhere:
    """Claim the check for this request, which came in at `since`. One statement decides, so of
    requests at the same time one gets it; a check of another question replaces the claim. A
    claim is returned with no transaction open."""
    kind, question = _question(brief)
    now, claim_id = datetime.now(UTC), uuid4()
    taken = {
        "question": question,
        "claim_id": claim_id,
        "claimed_until": now + lease,
        "answered_at": None,
        "ai_unavailable_reason": None,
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
        return Elsewhere(answered=True, reason=other.ai_unavailable_reason)
    return RUNNING


def end_check(session: Session, claim_id: UUID, result: AIResult[object]) -> None:
    """End the claim once the result is stored, or without a value: a waiting request then makes
    the check itself. Nothing when another request has taken the check meanwhile."""
    now = datetime.now(UTC)
    _end(
        session,
        claim_id,
        claimed_until=now,
        answered_at=None if result.value is None else now,
        ai_unavailable_reason=result.reason,
    )


def _end(session: Session, claim_id: UUID, **values: object) -> None:
    session.exec(
        update(RunningCheck)
        .where(col(RunningCheck.claim_id) == claim_id, col(RunningCheck.answered_at).is_(None))
        .values(**values)
        .execution_options(synchronize_session=False)
    )
    session.commit()


@asynccontextmanager
async def ending_if_it_breaks(
    session: Session, claimed: Claimed[Any] | Elsewhere | None
) -> AsyncGenerator[None]:
    """The scope of the paid calls and the storing: an error, or a cancellation, ends the claim
    of a check that is not answered yet, so that nobody waits for it. An answer stays."""
    try:
        yield
    except BaseException:
        if isinstance(claimed, Claimed):
            with CancelScope(shield=True):
                await run_in_threadpool(give_up, session, claimed.id)
        raise


def give_up(session: Session, claim_id: UUID) -> None:
    """End the claim of a check that an error stopped, unless it is answered."""
    try:
        session.rollback()
        _end(session, claim_id, claimed_until=datetime.now(UTC))
    except SQLAlchemyError as error:  # the claim ends by itself; the first error matters more
        logger.error("The claim of a check could not be ended (%s)", type(error).__name__)


async def claimed_or_answered[B](
    claim: Callable[[datetime], Claimed[B] | Elsewhere | None],
    wait_seconds: float,
    is_disconnected: Callable[[], Awaitable[bool]],
) -> Claimed[B] | Elsewhere | None:
    """The check this request is to make; None when there is none to make. Another request's when
    that one answered it meanwhile, so what is stored is the result, or is still at it once this
    one gives up. `claim` is asked in a thread, again and again, for as long as the AI calls of
    the other request can last."""
    since = datetime.now(UTC)
    clock = asyncio.get_running_loop()
    give_up = clock.time() + wait_seconds
    while (claimed := await run_in_threadpool(claim, since)) is RUNNING:
        if clock.time() >= give_up or await is_disconnected():
            break
        await asyncio.sleep(CHECK_AGAIN_SECONDS)
    return claimed


def _question(brief: MarketBrief | NeedsBrief | Evidence) -> tuple[CheckKind, str]:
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
        case Evidence():
            kind = CheckKind.REVIEW
            asked = ()  # whatever the step and the text: one review of a roadmap at a time
    return kind, sha256(repr(asked).encode()).hexdigest()
