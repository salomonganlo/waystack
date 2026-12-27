"""The hosted site's sign-in (#260, ADR 0006). In local mode these routes do not exist: the
website shows the profile picker."""

from enum import StrEnum

from fastapi import APIRouter, FastAPI, Request, status
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import RedirectResponse, Response
from starlette.exceptions import HTTPException
from starlette.middleware.sessions import Session as CookieSession

from app import accounts
from app.accounts import AccountDeleted, NoVerifiedEmail, TemporaryEmail
from app.api.v1.problems import http_error
from app.auth.sign_in import (
    CALLBACK_PATH,
    MOVED,
    PROVE,
    PendingSignIn,
    SignIn,
    SignInRefused,
    SignInUnavailable,
)
from app.csrf import InvalidCsrfToken
from app.web import (
    ACCOUNT_PAGE,
    PENDING_SIGN_IN_KEY,
    WEB_SESSION_KEY,
    CurrentTime,
    DbSession,
    EmailFingerprints,
    SignInService,
)

router = APIRouter()


class Problem(StrEnum):
    """A sign-in or sign-out that did not work. The website has a page for each, which says what
    happened and what to do (`frontend/src/pages/account/SignInProblem.tsx`)."""

    EXPIRED = "expired"
    CANCELLED = "cancelled"
    UNAVAILABLE = "unavailable"
    NO_VERIFIED_EMAIL = "no-verified-email"
    TEMPORARY_EMAIL = "temporary-email"
    ACCOUNT_DELETED = "account-deleted"
    STILL_SIGNED_IN_THERE = "still-signed-in-there"
    SIGN_OUT_REFUSED = "sign-out-refused"
    SIGN_OUT_EVERYWHERE_REFUSED = "sign-out-everywhere-refused"


REFUSED_SIGN_OUTS = {
    "/auth/logout": Problem.SIGN_OUT_REFUSED,
    "/account/sign-out-everywhere": Problem.SIGN_OUT_EVERYWHERE_REFUSED,
}


def _problem(problem: Problem) -> Response:
    return _redirect(f"/sign-in-problem/{problem}")


def _refused(request: Request, problem: Problem) -> Response:
    """The answer to a request that changes nothing. It sets no cookie. The same callback may have
    arrived twice, and a cookie made from this request's would replace the session that the other
    one has just opened. A sign-out forged by another site comes without the cookie, and a new one
    would end the session after all."""
    request.scope["session"] = CookieSession()  # unchanged, so `SessionMiddleware` sends nothing
    return _problem(problem)


def _redirect(address: str) -> Response:
    return RedirectResponse(address, status.HTTP_303_SEE_OTHER)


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
        return _problem(Problem.UNAVAILABLE)
    request.session[PENDING_SIGN_IN_KEY] = pending.model_dump()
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
        return _refused(request, Problem.EXPIRED)
    if pending.expired or answer.get("iss", service.issuer) != service.issuer:  # RFC 9207
        return _refused(request, Problem.EXPIRED)
    if "error" in answer:
        return _refused(request, Problem.CANCELLED)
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
        return _refused(request, Problem.EXPIRED)
    except SignInUnavailable:
        return _refused(request, Problem.UNAVAILABLE)
    except NoVerifiedEmail:
        return _refused(request, Problem.NO_VERIFIED_EMAIL)
    except TemporaryEmail:
        return _refused(request, Problem.TEMPORARY_EMAIL)
    except AccountDeleted:
        return _refused(request, Problem.ACCOUNT_DELETED)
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
    sessions here have ended already. The service sends everyone back to the start page."""
    request.session.clear()
    try:
        address = await service.sign_out_address()
    except SignInUnavailable:
        return _problem(Problem.STILL_SIGNED_IN_THERE)
    return _redirect(address)


def answer_refused_sign_outs(app: FastAPI) -> None:
    """A sign-out is a plain form, so what refuses its CSRF token is what the person sees: a page,
    not the framework's JSON. The check itself is `verify_csrf`'s, and nothing is signed out."""
    app.add_exception_handler(InvalidCsrfToken, _refused_token)


async def _refused_token(request: Request, exc: Exception) -> Response:
    assert isinstance(exc, HTTPException)
    problem = REFUSED_SIGN_OUTS.get(request.url.path)
    if problem is None:
        return await http_error(request, exc)
    return _refused(request, problem)
