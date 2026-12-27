"""JSON API: sign out everywhere (#306), download everything of the developer, or delete it for
good (#262)."""

from typing import Annotated, Literal

from fastapi import APIRouter, Request, Response
from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel, Field

from app import accounts
from app.api.v1.dependencies import ApiAccountHolder
from app.api.v1.problems import (
    NOT_FOUND,
    RECENT_SIGN_IN_NEEDED,
    WRITE_PROBLEMS,
    ProblemError,
    invalid,
    problem_responses,
)
from app.api.v1.schemas import RequestModel
from app.auth.sign_in import SignInUnavailable
from app.data_export import DataExport, export_data
from app.web import CurrentTime, DbSession, EmailFingerprints, Graph, SignInService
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


class DeletionOut(BaseModel):
    """The developer's data is gone from Waystack."""

    sign_in_account: Literal["none", "deleted", "being deleted"] = Field(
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
