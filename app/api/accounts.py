"""The hosted site's start page and its sign-in (#260, ADR 0006). In local mode these routes do
not exist: the profile picker (`app/api/developers.py`) takes their place."""

from dataclasses import dataclass
from typing import Annotated

from fastapi import APIRouter, Depends, Request, status
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import HTMLResponse, RedirectResponse, Response

from app import accounts
from app.accounts import NoVerifiedEmail, TemporaryEmail
from app.auth.sign_in import (
    CALLBACK_PATH,
    PendingSignIn,
    SignIn,
    SignInRefused,
    SignInUnavailable,
)
from app.web import (
    PENDING_SIGN_IN_KEY,
    WEB_SESSION_KEY,
    CurrentTime,
    DbSession,
    Graph,
    SessionDeveloper,
    open_home,
    templates,
)

router = APIRouter()


def get_sign_in(request: Request) -> SignIn:
    """The sign-in service: tests replace it with one that asks a fake issuer."""
    return request.app.state.sign_in


Service = Annotated[SignIn, Depends(get_sign_in)]


@dataclass(frozen=True, slots=True)
class Problem:
    """A page for a sign-in that did not work: what happened and what to do, nothing internal."""

    status: int
    title: str
    text: str
    action: str = "Sign in again"
    other_account: bool = False
    """Offer to leave the sign-in service too: else it signs the same person in again."""


EXPIRED = Problem(
    status.HTTP_400_BAD_REQUEST,
    "This sign-in is no longer valid",
    "It took too long, was already used, or was started in another browser or tab. Nothing"
    " went wrong with your account: start again.",
)
CANCELLED = Problem(
    status.HTTP_400_BAD_REQUEST,
    "You are not signed in",
    "The sign-in was cancelled or did not finish. You can start again whenever you like.",
)
UNAVAILABLE = Problem(
    status.HTTP_503_SERVICE_UNAVAILABLE,
    "Signing in does not work right now",
    "The sign-in service does not answer as it should. Your data is safe: please try again in a"
    " few minutes.",
    action="Try again",
)
NO_VERIFIED_EMAIL = Problem(
    status.HTTP_403_FORBIDDEN,
    "Waystack needs a verified email",
    "The account you signed in with has no verified email address, so no Waystack account was"
    " opened. Verify an email address with the service you used, or sign in with an email"
    " address and a password, and confirm the code we send you.",
    other_account=True,
)
TEMPORARY_EMAIL = Problem(
    status.HTTP_403_FORBIDDEN,
    "Waystack does not accept temporary email addresses",
    "The address you signed in with is from a temporary-email service. Sign in with an address"
    " you will keep: we write to it only about your account.",
    other_account=True,
)
STILL_SIGNED_IN_THERE = Problem(
    status.HTTP_503_SERVICE_UNAVAILABLE,
    "You are signed out of Waystack",
    "The sign-in service does not answer, so you may still be signed in there. On a shared"
    " computer, close the browser, or sign out again in a few minutes.",
    other_account=True,
)


def _never_stored(response: Response) -> Response:
    response.headers["Cache-Control"] = "no-store"
    return response


def _problem(request: Request, problem: Problem) -> Response:
    page = templates.TemplateResponse(
        request, "sign_in_problem.html", {"problem": problem}, status_code=problem.status
    )
    return _never_stored(page)


def _redirect(address: str) -> Response:
    return _never_stored(RedirectResponse(address, status.HTTP_303_SEE_OTHER))


@router.get("/", response_class=HTMLResponse)
def start_page(
    request: Request, session: DbSession, graph: Graph, developer: SessionDeveloper
) -> Response:
    """Home: the signed-in developer's active roadmap, else their skill profile; signed out,
    what Waystack is and "Sign in"."""
    if developer is None:
        return templates.TemplateResponse(request, "start.html")
    return open_home(session, graph, developer)


@router.get("/auth/login")
async def login(request: Request, service: Service) -> Response:
    """Send the browser to the sign-in service. Someone still signed in there comes straight
    back, with a new session."""
    if request.headers.get("host", "").lower() != service.host:
        # Another of our names: the callback comes to `PUBLIC_URL`, so its cookie must be there.
        return _redirect(service.login_page)
    try:
        address, pending = await service.start()
    except SignInUnavailable:
        return _problem(request, UNAVAILABLE)
    request.session[PENDING_SIGN_IN_KEY] = pending.model_dump()
    return _redirect(address)


@router.get(CALLBACK_PATH)
async def callback(
    request: Request, session: DbSession, service: Service, now: CurrentTime
) -> Response:
    """Where the sign-in service sends the browser back. Only the sign-in this very browser
    started counts, once; the way on is always the home page."""
    answer = request.query_params
    pending = PendingSignIn.read(request.session.get(PENDING_SIGN_IN_KEY))
    if pending is None or not pending.answers(answer.get("state", "")):
        # The pending sign-in stays: a link from elsewhere must not end one.
        return _problem(request, EXPIRED)
    del request.session[PENDING_SIGN_IN_KEY]
    if pending.expired or answer.get("iss", service.issuer) != service.issuer:  # RFC 9207
        return _problem(request, EXPIRED)
    if "error" in answer:
        return _problem(request, CANCELLED)
    try:
        person = await service.finish(answer.get("code", ""), pending)
        raw = await run_in_threadpool(
            accounts.sign_in,
            session,
            person,
            now=now,
            previous=request.session.get(WEB_SESSION_KEY),
        )
    except SignInRefused:
        return _problem(request, EXPIRED)
    except SignInUnavailable:
        return _problem(request, UNAVAILABLE)
    except NoVerifiedEmail:
        return _problem(request, NO_VERIFIED_EMAIL)
    except TemporaryEmail:
        return _problem(request, TEMPORARY_EMAIL)
    request.session.clear()  # nothing from before the sign-in lives on, its CSRF token included
    request.session[WEB_SESSION_KEY] = raw
    return _redirect("/")


@router.post("/auth/logout")
async def logout(request: Request, session: DbSession, service: Service) -> Response:
    """End the session here, then the one at the sign-in service: else the next "Sign in" would
    sign the same person in without a question. Works without a session too ("Use another
    account")."""
    raw = request.session.get(WEB_SESSION_KEY)
    if isinstance(raw, str):
        await run_in_threadpool(accounts.sign_out, session, raw)
    request.session.clear()
    try:
        return _redirect(await service.sign_out_address())
    except SignInUnavailable:
        return _problem(request, STILL_SIGNED_IN_THERE)
