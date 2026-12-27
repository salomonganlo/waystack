"""The "Your account" page (#262): sign out everywhere, download everything, or delete it for good.

Someone whose email Waystack refuses today opens this page and no other. On the hosted site a
deletion needs a new proof of who they are at the sign-in service, a few minutes old at most.
"""

from datetime import UTC, datetime
from typing import Annotated

from fastapi import APIRouter, FastAPI, Form, HTTPException, Request, status
from fastapi.concurrency import run_in_threadpool
from fastapi.exception_handlers import http_exception_handler
from fastapi.responses import HTMLResponse, Response
from sqlalchemy.exc import IntegrityError, InvalidRequestError
from sqlalchemy.orm.exc import StaleDataError
from sqlmodel import Session

from app import accounts
from app.accounts import PROOF_LASTS
from app.api.accounts import leave
from app.api.v1.problems import NOT_SIGNED_IN, is_api, problem_answer
from app.auth.sign_in import PROVE
from app.data_export import export_data, export_filename
from app.models import Developer
from app.roadmaps import Roadmaps
from app.site_header import NavItem, site_header
from app.web import (
    ACCOUNT_PAGE,
    AccountHolder,
    CurrentAccountHolder,
    CurrentTime,
    DbSession,
    EmailFingerprints,
    Graph,
    SignInService,
    Today,
    signed_out,
    templates,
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

router = APIRouter(prefix=ACCOUNT_PAGE)


@router.get("", response_class=HTMLResponse)
def show_account(
    request: Request,
    session: DbSession,
    graph: Graph,
    holder: CurrentAccountHolder,
    today: Today,
    now: CurrentTime,
) -> HTMLResponse:
    signed_in = holder.signed_in
    opens_everything = signed_in is None or signed_in.opens_everything
    header = (
        site_header(Roadmaps(session, graph, holder.developer), today, NavItem.ACCOUNT)
        if opens_everything
        else {}
    )
    return templates.TemplateResponse(
        request,
        "your_account.html",
        {
            "developer": holder.developer,
            "account": signed_in.account if signed_in else None,
            "email_refusal": signed_in.web_session.email_refusal if signed_in else None,
            # The kept fingerprint goes when the month ends, in UTC as in the ledger.
            "month": f"{now.astimezone(UTC):%B %Y}",
            "proof_needed": needs_new_proof(holder, now),
            "proof_minutes": int(PROOF_LASTS.total_seconds() // 60),
            "prove_link": f"/auth/login?{PROVE}=1",
            "confirmation": CONFIRMATION,
            **header,
        },
    )


@router.post("/sign-out-everywhere")
async def sign_out_everywhere(
    request: Request, session: DbSession, holder: CurrentAccountHolder, service: SignInService
) -> Response:
    """End every session of the developer, in all their browsers, then the one that this
    browser has at the sign-in service. In local mode nobody signs in: not found."""
    if holder.signed_in is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Nobody signs in in local mode.")
    await run_in_threadpool(accounts.sign_out_everywhere, session, holder.developer)
    return await leave(request, service)


@router.get("/export")
def download(
    session: DbSession, graph: Graph, holder: CurrentAccountHolder, now: CurrentTime
) -> Response:
    """Everything of the developer as one JSON file, built now and kept nowhere."""
    export = export_data(session, graph, holder.developer, now=now)
    return Response(
        export.model_dump_json(indent=2),
        media_type="application/json",
        headers={
            "Content-Disposition": f'attachment; filename="{export_filename(now)}"',
            "Cache-Control": "no-store",
        },
    )


@router.post("/deletion", response_class=HTMLResponse)
async def delete(
    request: Request,
    session: DbSession,
    holder: CurrentAccountHolder,
    now: CurrentTime,
    fingerprints: EmailFingerprints,
    confirmation: Annotated[str, Form()] = "",
) -> HTMLResponse:
    """Delete everything of the developer for good, once they have typed the confirmation."""
    if refused := await run_in_threadpool(_refusal, holder, now, confirmation):
        error, status_code = refused
        return templates.TemplateResponse(
            request, "account_deletion_refused.html", {"error": error}, status_code=status_code
        )
    person = await run_in_threadpool(delete_here, session, holder, fingerprints, now)
    everywhere = person is None or await delete_at_sign_in(get_sign_in_removals(request), person)
    request.session.clear()
    return templates.TemplateResponse(request, "account_deleted.html", {"everywhere": everywhere})


def _refusal(holder: AccountHolder, now: datetime, confirmation: str) -> tuple[str, int] | None:
    if needs_new_proof(holder, now):
        return PROOF_NEEDED, status.HTTP_403_FORBIDDEN
    if not is_confirmed(confirmation):
        return WRONG_CONFIRMATION, status.HTTP_422_UNPROCESSABLE_CONTENT
    return None


# --- Requests that were under way when their developer was deleted ---------------------------


def answer_deleted_developers(app: FastAPI) -> None:
    """A request that waited for the AI meanwhile finds its rows gone, or may not store new
    ones. Nothing of it is kept, and it is answered as signed out, not as a server error."""
    for error in (IntegrityError, InvalidRequestError, StaleDataError):
        app.add_exception_handler(error, _answer_if_deleted)


async def _answer_if_deleted(request: Request, exc: Exception) -> Response:
    if not await run_in_threadpool(_was_deleted, request):
        raise exc  # a real error: logged and answered as any other
    if is_api(request):
        return problem_answer(NOT_SIGNED_IN, "Your data was deleted meanwhile.")
    return await http_exception_handler(request, signed_out(request))


def _was_deleted(request: Request) -> bool:
    """Whether the request began with a signed-in developer who does not exist any more."""
    developer_id: int | None = getattr(request.state, "developer_id", None)
    if developer_id is None:
        return False
    with Session(request.app.state.engine) as session:
        return session.get(Developer, developer_id) is None
