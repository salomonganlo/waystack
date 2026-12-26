"""The hosted site's start page and its sign-in (#260, ADR 0006). In local mode these routes do
not exist: the profile picker (`app/api/developers.py`) takes their place."""

from dataclasses import dataclass

from fastapi import APIRouter, Request, status
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from starlette.middleware.sessions import Session as CookieSession

from app import accounts
from app.accounts import AccountDeleted, NoVerifiedEmail, TemporaryEmail
from app.auth.sign_in import (
    CALLBACK_PATH,
    MOVED,
    PROVE,
    PendingSignIn,
    SignIn,
    SignInRefused,
    SignInUnavailable,
)
from app.csrf import csrf_token
from app.web import (
    ACCOUNT_PAGE,
    PENDING_SIGN_IN_KEY,
    WEB_SESSION_KEY,
    CurrentTime,
    DbSession,
    EmailFingerprints,
    Graph,
    SessionDeveloper,
    SignInService,
    WebSignedIn,
    open_home,
    templates,
)

router = APIRouter()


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
ACCOUNT_DELETED = Problem(
    status.HTTP_403_FORBIDDEN,
    "This account was deleted",
    "Its data is gone from Waystack for good. If you can still sign in with it at the sign-in"
    " service, that service is still removing it, which can take a few hours. After that you can"
    " sign up again, with the same email address too, and start with an empty profile.",
    other_account=True,
)
STILL_SIGNED_IN_THERE = Problem(
    status.HTTP_503_SERVICE_UNAVAILABLE,
    "You are signed out of Waystack",
    "The sign-in service does not answer, so you may still be signed in there. On a shared"
    " computer, close the browser, or sign out again in a few minutes.",
    other_account=True,
)


def _problem(request: Request, problem: Problem) -> Response:
    return templates.TemplateResponse(
        request, "sign_in_problem.html", {"problem": problem}, status_code=problem.status
    )


def _refused(request: Request, problem: Problem) -> Response:
    """The page for a callback that signs nobody in. It sets no cookie: the same callback may have
    arrived twice, and a cookie made from this request's would replace the session that the other
    one has just opened."""
    page = _problem(request, problem)
    request.scope["session"] = CookieSession()  # unchanged, so `SessionMiddleware` sends nothing
    return page


def _redirect(address: str) -> Response:
    return RedirectResponse(address, status.HTTP_303_SEE_OTHER)


@router.get("/", response_class=HTMLResponse)
def start_page(
    request: Request,
    session: DbSession,
    graph: Graph,
    developer: SessionDeveloper,
    signed_in: WebSignedIn,
) -> Response:
    """Home: the signed-in developer's active roadmap, else their skill profile; signed out,
    what Waystack is and "Sign in". A session that only opens "Your account" goes there."""
    if developer is None:
        if signed_in is not None:
            return _redirect(ACCOUNT_PAGE)
        return templates.TemplateResponse(request, "start.html")
    return open_home(session, graph, developer)


@router.get("/auth/login")
async def login(request: Request, service: SignInService) -> Response:
    """Send the browser to the sign-in service. Someone still signed in there comes straight
    back, with a new session; with `prove` in the query, only after they have shown there again
    who they are, and then to "Your account", which asks that before a deletion."""
    prove = PROVE in request.query_params
    if not service.is_at_home(request.headers["host"]) and MOVED not in request.query_params:
        # Another of our names: the callback comes to `PUBLIC_URL`, so its cookie must be there.
        # Once only: a proxy may send us one and the same `Host` for every address.
        return _redirect(service.login_page(prove=prove))
    try:
        address, pending = await service.start(prove=prove)
    except SignInUnavailable:
        return _problem(request, UNAVAILABLE)
    request.session[PENDING_SIGN_IN_KEY] = pending.model_dump()
    csrf_token(request)  # made now, for the form of a refusal: that page sets no cookie
    return _redirect(address)


@router.get(CALLBACK_PATH)
async def callback(
    request: Request,
    session: DbSession,
    service: SignInService,
    fingerprints: EmailFingerprints,
    now: CurrentTime,
) -> Response:
    """Where the sign-in service sends the browser back. Only the sign-in this very browser
    started counts, and the sign-in service takes its code once. A refusal leaves the cookie as it
    is (`_refused`); the way on is always the home page."""
    answer = request.query_params
    pending = PendingSignIn.read(request.session.get(PENDING_SIGN_IN_KEY))
    if pending is None or not pending.answers(answer.get("state", "")):
        return _refused(request, EXPIRED)
    if pending.expired or answer.get("iss", service.issuer) != service.issuer:  # RFC 9207
        return _refused(request, EXPIRED)
    if "error" in answer:
        return _refused(request, CANCELLED)
    try:
        person = await service.finish(answer.get("code", ""), pending)
        assert fingerprints is not None  # this router is the hosted site's
        raw = await run_in_threadpool(
            accounts.sign_in,
            session,
            person,
            fingerprints,
            now=now,
            previous=request.session.get(WEB_SESSION_KEY),
        )
    except SignInRefused:
        return _refused(request, EXPIRED)
    except SignInUnavailable:
        return _refused(request, UNAVAILABLE)
    except NoVerifiedEmail:
        return _refused(request, NO_VERIFIED_EMAIL)
    except TemporaryEmail:
        return _refused(request, TEMPORARY_EMAIL)
    except AccountDeleted:
        return _refused(request, ACCOUNT_DELETED)
    request.session.clear()  # nothing from before the sign-in lives on, its CSRF token included
    request.session[WEB_SESSION_KEY] = raw
    return _redirect(f"{ACCOUNT_PAGE}#delete" if pending.prove else "/")


@router.post("/auth/logout")
async def logout(request: Request, session: DbSession, service: SignInService) -> Response:
    """End the session here, then the one at the sign-in service: else the next "Sign in" would
    sign the same person in without a question. Works without a session too ("Use another
    account")."""
    raw = request.session.get(WEB_SESSION_KEY)
    if isinstance(raw, str):
        await run_in_threadpool(accounts.sign_out, session, raw)
    return await leave(request, service)


async def leave(request: Request, service: SignIn) -> Response:
    """Empty the cookie and send the browser to end its session at the sign-in service; the
    sessions here have ended already."""
    request.session.clear()
    try:
        return _redirect(await service.sign_out_address())
    except SignInUnavailable:
        return _problem(request, STILL_SIGNED_IN_THERE)
