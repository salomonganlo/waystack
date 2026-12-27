"""The hosted site's start page and its sign-in (#260, ADR 0006). In local mode these routes do
not exist: the profile picker (`app/api/developers.py`) takes their place."""

from dataclasses import dataclass

from fastapi import APIRouter, FastAPI, Request, status
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from starlette.exceptions import HTTPException
from starlette.middleware.sessions import Session as CookieSession

from app import accounts
from app.accounts import AccountDeleted, NoVerifiedEmail, TemporaryEmail
from app.api.v1.problems import http_error
from app.auth.sign_in import (
    CALLBACK_PATH,
    MOVED,
    PROVE,
    WEBSITE,
    PendingSignIn,
    SignIn,
    SignInRefused,
    SignInUnavailable,
)
from app.csrf import SESSION_TOKEN_KEY, InvalidCsrfToken, csrf_token
from app.htmx import is_htmx
from app.web import (
    ACCOUNT_PAGE,
    PENDING_SIGN_IN_KEY,
    TO_WEBSITE_KEY,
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
from app.website import WEBSITE_PATH

router = APIRouter()


@dataclass(frozen=True, slots=True)
class Problem:
    """A page for a sign-in that did not work: what happened and what to do, nothing internal.
    The website has a page of its own for each `name` (`frontend/src/pages/account/`)."""

    name: str
    status: int
    title: str
    text: str
    action: str = "Sign in again"
    other_account: bool = False
    """Offer to leave the sign-in service too: else it signs the same person in again."""
    refused_form: str | None = None
    """The address of a sign-out that was refused, to send again with `action`."""


EXPIRED = Problem(
    "expired",
    status.HTTP_400_BAD_REQUEST,
    "This sign-in is no longer valid",
    "It took too long, was already used, or was started in another browser or tab. Nothing"
    " went wrong with your account: start again.",
)
CANCELLED = Problem(
    "cancelled",
    status.HTTP_400_BAD_REQUEST,
    "You are not signed in",
    "The sign-in was cancelled or did not finish. You can start again whenever you like.",
)
UNAVAILABLE = Problem(
    "unavailable",
    status.HTTP_503_SERVICE_UNAVAILABLE,
    "Signing in does not work right now",
    "The sign-in service does not answer as it should. Your data is safe: please try again in a"
    " few minutes.",
    action="Try again",
)
NO_VERIFIED_EMAIL = Problem(
    "no-verified-email",
    status.HTTP_403_FORBIDDEN,
    "Waystack needs a verified email",
    "The account you signed in with has no verified email address, so no Waystack account was"
    " opened. Verify an email address with the service you used, or sign in with an email"
    " address and a password, and confirm the code we send you.",
    other_account=True,
)
TEMPORARY_EMAIL = Problem(
    "temporary-email",
    status.HTTP_403_FORBIDDEN,
    "Waystack does not accept temporary email addresses",
    "The address you signed in with is from a temporary-email service. Sign in with an address"
    " you will keep: we write to it only about your account.",
    other_account=True,
)
ACCOUNT_DELETED = Problem(
    "account-deleted",
    status.HTTP_403_FORBIDDEN,
    "This account was deleted",
    "Its data is gone from Waystack for good. If you can still sign in with it at the sign-in"
    " service, that service is still removing it, which can take a few hours. After that you can"
    " sign up again, with the same email address too, and start with an empty profile.",
    other_account=True,
)
STILL_SIGNED_IN_THERE = Problem(
    "still-signed-in-there",
    status.HTTP_503_SERVICE_UNAVAILABLE,
    "You are signed out of Waystack",
    "The sign-in service does not answer, so you may still be signed in there. On a shared"
    " computer, close the browser, or sign out again in a few minutes.",
    other_account=True,
)


def _sign_out_refused(name: str, address: str, action: str) -> Problem:
    return Problem(
        name,
        status.HTTP_403_FORBIDDEN,
        "You were not signed out",
        "The page you came from was out of date, for example because you signed in or out in"
        " another tab since. So nothing was changed: please try again here.",
        action=action,
        refused_form=address,
    )


REFUSED_SIGN_OUTS = {
    refused.refused_form: refused
    for refused in (
        _sign_out_refused("sign-out-refused", "/auth/logout", "Sign out"),
        _sign_out_refused(
            "sign-out-everywhere-refused", "/account/sign-out-everywhere", "Sign out everywhere"
        ),
    )
}


def _problem(request: Request, problem: Problem, *, website: bool) -> Response:
    if website:
        return _redirect(f"{WEBSITE_PATH}/sign-in-problem/{problem.name}")
    return templates.TemplateResponse(
        request,
        "sign_in_problem.html",
        # Without the cookie, the page's own CSRF token is no use.
        {"problem": problem, "has_token": SESSION_TOKEN_KEY in request.session},
        status_code=problem.status,
    )


def _refused(request: Request, problem: Problem, *, website: bool = False) -> Response:
    """The page for a request that changes nothing. It sets no cookie. The same callback may have
    arrived twice, and a cookie made from this request's would replace the session that the other
    one has just opened. A sign-out forged by another site comes without the cookie, and a new one
    would end the session after all."""
    page = _problem(request, problem, website=website)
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
        if request.session.pop(TO_WEBSITE_KEY, False):  # back from a sign-out they began there
            return _redirect(f"{WEBSITE_PATH}/")
        return templates.TemplateResponse(request, "start.html")
    return open_home(session, graph, developer)


@router.get("/auth/login")
async def login(request: Request, service: SignInService) -> Response:
    """Send the browser to the sign-in service. Someone still signed in there comes straight
    back, with a new session; with `prove` in the query, only after they have shown there again
    who they are, and then to "Your account", which asks that before a deletion. With `website`
    they end on the React website, whatever happens."""
    prove, website = PROVE in request.query_params, WEBSITE in request.query_params
    if not service.is_at_home(request.headers["host"]) and MOVED not in request.query_params:
        # Another of our names: the callback comes to `PUBLIC_URL`, so its cookie must be there.
        # Once only: a proxy may send us one and the same `Host` for every address.
        return _redirect(service.login_page(prove=prove, website=website))
    try:
        address, pending = await service.start(prove=prove, website=website)
    except SignInUnavailable:
        return _problem(request, UNAVAILABLE, website=website)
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
        return _refused(request, EXPIRED, website=pending is not None and pending.website)
    website = pending.website
    if pending.expired or answer.get("iss", service.issuer) != service.issuer:  # RFC 9207
        return _refused(request, EXPIRED, website=website)
    if "error" in answer:
        return _refused(request, CANCELLED, website=website)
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
        return _refused(request, EXPIRED, website=website)
    except SignInUnavailable:
        return _refused(request, UNAVAILABLE, website=website)
    except NoVerifiedEmail:
        return _refused(request, NO_VERIFIED_EMAIL, website=website)
    except TemporaryEmail:
        return _refused(request, TEMPORARY_EMAIL, website=website)
    except AccountDeleted:
        return _refused(request, ACCOUNT_DELETED, website=website)
    request.session.clear()  # nothing from before the sign-in lives on, its CSRF token included
    request.session[WEB_SESSION_KEY] = raw
    home = WEBSITE_PATH if website else ""
    return _redirect(f"{home}{ACCOUNT_PAGE}#delete" if pending.prove else f"{home}/")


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
    sessions here have ended already. The service sends everyone back to the start page, so the
    cookie remembers whom that page has to send on to the React website."""
    website = WEBSITE in request.query_params
    request.session.clear()
    try:
        address = await service.sign_out_address()
    except SignInUnavailable:
        return _problem(request, STILL_SIGNED_IN_THERE, website=website)
    if website:
        request.session[TO_WEBSITE_KEY] = True
    return _redirect(address)


def answer_refused_sign_outs(app: FastAPI) -> None:
    """A sign-out is a plain form, so what refuses its CSRF token is what the person sees: a page,
    not the framework's JSON. The check itself is `verify_csrf`'s, and nothing is signed out."""
    app.add_exception_handler(InvalidCsrfToken, _refused_token)


async def _refused_token(request: Request, exc: Exception) -> Response:
    assert isinstance(exc, HTTPException)
    problem = REFUSED_SIGN_OUTS.get(request.url.path)
    if problem is None or is_htmx(request):  # htmx loads the page again by itself
        return await http_error(request, exc)
    return _refused(request, problem, website=WEBSITE in request.query_params)
