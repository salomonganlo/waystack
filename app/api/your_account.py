"""What "Your account" does without the JSON API (#262): sign out everywhere, a form that sends the
browser on to the sign-in service, and download everything as a file. Also for someone whose email
Waystack refuses today.
"""

from fastapi import APIRouter, FastAPI, HTTPException, Request, status
from fastapi.concurrency import run_in_threadpool
from fastapi.exception_handlers import http_exception_handler
from fastapi.responses import Response
from sqlalchemy.exc import IntegrityError, InvalidRequestError
from sqlalchemy.orm.exc import StaleDataError
from sqlmodel import Session

from app import accounts
from app.api.accounts import leave
from app.api.v1.problems import NOT_SIGNED_IN, is_api, problem_answer
from app.data_export import export_data, export_filename
from app.models import Developer
from app.web import (
    ACCOUNT_PAGE,
    CurrentAccountHolder,
    CurrentTime,
    DbSession,
    Graph,
    SignInService,
    signed_out,
)

router = APIRouter(prefix=ACCOUNT_PAGE)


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
