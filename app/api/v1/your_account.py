"""JSON API: "Your account": what it shows (#301), sign out everywhere (#306), download everything
of the developer, or delete it for good (#262)."""

from calendar import monthrange
from datetime import UTC, date
from typing import Annotated, Literal

from fastapi import APIRouter, Request, Response
from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel, Field

from app import accounts
from app.accounts import PROOF_LASTS
from app.api.v1.dependencies import ApiAccountHolder
from app.api.v1.problems import (
    NOT_FOUND,
    RECENT_SIGN_IN_NEEDED,
    WRITE_PROBLEMS,
    ProblemError,
    invalid,
    problem_responses,
)
from app.api.v1.profile_settings import AllowanceUseOut
from app.api.v1.schemas import RequestModel
from app.auth.sign_in import SignInUnavailable
from app.data_export import DataExport, export_data
from app.models import EmailRefusal
from app.web import (
    CurrentTime,
    DbSession,
    EmailFingerprints,
    Graph,
    SignInService,
    own_allowance_use,
)
from app.your_account import (
    CONFIRMATION,
    PROOF_NEEDED,
    WRONG_CONFIRMATION,
    delete_at_sign_in,
    delete_here,
    get_sign_in_removals,
    is_confirmed,
    needs_new_proof,
)

router = APIRouter(prefix="/account", tags=["Your account"])


class DeletionRules(BaseModel):
    """What deleting everything takes."""

    confirmation: str = Field(description="The words to type.")
    new_sign_in_needed: bool = Field(
        description="First sign in again, at `/auth/login?prove=1`. Never in local mode."
    )
    minutes_after_sign_in: int = Field(description="How long that new sign-in allows it.")


class AccountOut(BaseModel):
    """What "Your account" shows, also to someone who may open nothing else."""

    display_name: str
    email: str | None = Field(description="The last one Waystack accepted.")
    since: date | None = Field(description="The day (UTC) of the first sign-in, if people sign in.")
    email_refusal: EmailRefusal | None = Field(
        description="Why Waystack refuses the email of their last sign-in, so that only this"
        " opens; null when everything does."
    )
    ai_allowance: list[AllowanceUseOut] = Field(
        description="The month and the day; empty where no allowance applies."
    )
    usage_kept_until: date | None = Field(
        description="Up to the end of this day (UTC), a deletion now keeps a coded fingerprint"
        " of each email address that AI was used with this month. Null in local mode: none is"
        " kept."
    )
    deletion: DeletionRules


@router.get("", operation_id="get_account")
def show_account(
    request: Request,
    session: DbSession,
    holder: ApiAccountHolder,
    now: CurrentTime,
    response: Response,
) -> AccountOut:
    """Whose account this is, how much of the AI allowance is used, and what a deletion takes."""
    response.headers["Cache-Control"] = "no-store"
    developer, signed_in = holder.developer, holder.signed_in
    today = now.astimezone(UTC).date()
    month_end = today.replace(day=monthrange(today.year, today.month)[1])
    used = own_allowance_use(request, session, developer)
    return AccountOut(
        display_name=developer.display_name,
        email=signed_in.account.email if signed_in else developer.email,
        since=signed_in.account.created_at.date() if signed_in else None,
        email_refusal=signed_in.web_session.email_refusal if signed_in else None,
        ai_allowance=[AllowanceUseOut.of(use) for use in used],
        usage_kept_until=month_end if signed_in else None,
        deletion=DeletionRules(
            confirmation=CONFIRMATION,
            new_sign_in_needed=needs_new_proof(holder, now),
            minutes_after_sign_in=int(PROOF_LASTS.total_seconds() // 60),
        ),
    )


@router.get("/export", operation_id="export_data")
def export(
    session: DbSession,
    graph: Graph,
    holder: ApiAccountHolder,
    now: CurrentTime,
    response: Response,
) -> DataExport:
    """Everything Waystack holds of the developer, built now and kept nowhere."""
    response.headers["Cache-Control"] = "no-store"
    return export_data(session, graph, holder.developer, now=now)


class SignedOut(BaseModel):
    """Every session of the developer has ended, the one of this request included."""

    sign_out_address: str | None = Field(
        description="Send the browser here to end its session at the sign-in service too, else"
        " it can sign in again without a password. None while that service does not answer."
    )


@router.delete(
    "/sessions",
    operation_id="sign_out_everywhere",
    responses=problem_responses(*WRITE_PROBLEMS, NOT_FOUND),
)
async def sign_out_everywhere(
    request: Request, session: DbSession, holder: ApiAccountHolder, service: SignInService
) -> SignedOut:
    """Sign the developer out in all their browsers. Not found in local mode, where nobody
    signs in."""
    if holder.signed_in is None:
        raise ProblemError(NOT_FOUND, "Nobody signs in in local mode.")
    await run_in_threadpool(accounts.sign_out_everywhere, session, holder.developer)
    request.session.clear()
    try:
        return SignedOut(sign_out_address=await service.sign_out_address())
    except SignInUnavailable:
        return SignedOut(sign_out_address=None)


class Deletion(RequestModel):
    """The request to delete everything."""

    confirmation: Annotated[
        str, Field(description=f'"{CONFIRMATION}", typed by the person.', max_length=100)
    ]


SignInAccountOutcome = Literal["none", "deleted", "being deleted"]


class DeletionOut(BaseModel):
    """The developer's data is gone from Waystack."""

    sign_in_account: SignInAccountOutcome = Field(
        description="The account at the sign-in service (`none` in local mode). While it is"
        " being deleted, Waystack tries again by itself and refuses to sign the person in."
    )


@router.post(
    "/deletion",
    operation_id="delete_account",
    responses=problem_responses(*WRITE_PROBLEMS, RECENT_SIGN_IN_NEEDED),
)
async def delete(
    request: Request,
    session: DbSession,
    holder: ApiAccountHolder,
    now: CurrentTime,
    fingerprints: EmailFingerprints,
    deletion: Deletion,
) -> DeletionOut:
    """Delete everything of the developer at once and for good, their account included. On the
    hosted site they must first have signed in again, at `/auth/login?prove=1`, and if they used
    AI this month, a coded fingerprint of each email address they used it with stays with the cost
    of those calls until the month ends (UTC), and up to 30 days more in backups: signing up
    again gives no new AI allowance."""
    if await run_in_threadpool(needs_new_proof, holder, now):
        raise ProblemError(RECENT_SIGN_IN_NEEDED, PROOF_NEEDED)
    if not is_confirmed(deletion.confirmation):
        raise invalid("body.confirmation", WRONG_CONFIRMATION)
    person = await run_in_threadpool(delete_here, session, holder, fingerprints, now)
    request.session.clear()
    if person is None:
        return DeletionOut(sign_in_account="none")
    everywhere = await delete_at_sign_in(get_sign_in_removals(request), person)
    return DeletionOut(sign_in_account="deleted" if everywhere else "being deleted")
