"""Shared web plumbing: the request-scoped dependencies."""

from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, date, datetime
from typing import Annotated

from fastapi import Depends, HTTPException, Path, Request, status
from sqlalchemy import Engine
from sqlmodel import Session

from app import accounts
from app.accounts import SignedIn
from app.auth.sign_in import SignIn
from app.config import AppMode
from app.csrf import SESSION_TOKEN_KEY
from app.domain.budget import AllowanceUse
from app.domain.goal_templates import GoalTemplate
from app.domain.limits import Limits
from app.domain.skill_graph import SkillGraph
from app.github import GitHubClient
from app.kept_usage import Fingerprints
from app.ledger import Ledger
from app.llm.factory import ChatModels
from app.llm.tavily import ReadLink, SearchPosts, SearchResources
from app.models import Developer


def is_hosted(request: Request) -> bool:
    return request.app.state.app_mode is AppMode.HOSTED


def get_session(request: Request) -> Iterator[Session]:
    engine: Engine = request.app.state.engine
    with Session(engine) as session:
        yield session


def release_connection(session: Session) -> None:
    """End `session`'s transaction before a slow await, giving its connection back to the
    pool (D15). Loaded rows stay attached and reload on their next use, in a thread."""
    session.commit()


def get_skill_graph(request: Request) -> SkillGraph:
    return request.app.state.skill_graph


def get_goal_templates(request: Request) -> dict[str, GoalTemplate]:
    return request.app.state.goal_templates


def get_github_client(request: Request) -> GitHubClient:
    return request.app.state.github_client


def get_imports_per_hour(request: Request) -> int | None:
    """The most GitHub imports of one developer in an hour; None in local mode: no limit."""
    return request.app.state.github_imports_per_hour


ImportsPerHour = Annotated[int | None, Depends(get_imports_per_hour)]


def get_sign_in(request: Request) -> SignIn:
    """The sign-in service, on the hosted site only: tests replace it with one that asks a fake
    issuer."""
    return request.app.state.sign_in


SignInService = Annotated[SignIn, Depends(get_sign_in)]


def get_chat_models(request: Request) -> ChatModels:
    """The configured chat models: the one seam tests replace with fakes."""
    return request.app.state.chat_models


ConfiguredModels = Annotated[ChatModels, Depends(get_chat_models)]


def get_llm_deadline_seconds(request: Request) -> float:
    """The most one AI-backed request waits for all its AI calls together."""
    return request.app.state.llm_deadline_seconds


def get_link_reader(request: Request) -> ReadLink | None:
    """Tavily Extract for evidence links (None without a key): tests replace it."""
    return request.app.state.link_reader


def get_resource_search(request: Request) -> SearchResources | None:
    """Tavily Search for step resources (None without a key): tests replace it."""
    return request.app.state.resource_search


def get_market_search(request: Request) -> SearchPosts | None:
    """Tavily Search of job posts (None without a key): tests replace it."""
    return request.app.state.market_search


def get_today() -> date:
    """Today's date: a dependency, so tests can fix it."""
    return date.today()


def get_now() -> datetime:
    """The current time: a dependency, so tests can move it."""
    return datetime.now(UTC)


def get_email_fingerprints(request: Request) -> Fingerprints | None:
    """What a deleted account's AI use of this month is kept under; None in local mode."""
    return request.app.state.email_fingerprints


EmailFingerprints = Annotated[Fingerprints | None, Depends(get_email_fingerprints)]


# A row id in a URL: one a Postgres INTEGER can hold, so a huge one is refused (422), not a 500.
MAX_ROW_ID = 2**31 - 1
RowId = Annotated[int, Path(ge=1, le=MAX_ROW_ID)]
DbSession = Annotated[Session, Depends(get_session)]
Graph = Annotated[SkillGraph, Depends(get_skill_graph)]
GoalTemplates = Annotated[dict[str, GoalTemplate], Depends(get_goal_templates)]
GitHub = Annotated[GitHubClient, Depends(get_github_client)]
Today = Annotated[date, Depends(get_today)]
CurrentTime = Annotated[datetime, Depends(get_now)]


# What the signed cookie says about who is signed in: in local mode the developer chosen in the
# picker; on the hosted site the random value of a web session, never an ID.
SESSION_KEY = "developer_id"
WEB_SESSION_KEY = "web_session"
ACCOUNT_PAGE = "/account"
PENDING_SIGN_IN_KEY = "sign_in"  # a sign-in this browser started (`app/auth/sign_in.py`)


def get_current_developer_id(request: Request) -> int | None:
    developer_id = request.session.get(SESSION_KEY)
    return developer_id if isinstance(developer_id, int) else None


def forget_developer(request: Request) -> None:
    """Take everything about the signed-in developer out of the session, pending notices
    included: only its CSRF token stays, so a page still open can post (#207), and a sign-in
    under way in another tab."""
    for key in request.session.keys() - {SESSION_TOKEN_KEY, PENDING_SIGN_IN_KEY}:
        del request.session[key]


def get_signed_in(request: Request, session: DbSession, now: CurrentTime) -> SignedIn | None:
    """Whose web session the cookie brings; None in local mode, where there are none. A request
    with an `Authorization` header is judged by it alone, never by its cookie (ADR 0006)."""
    raw = request.session.get(WEB_SESSION_KEY)
    if "authorization" in request.headers or not is_hosted(request) or not isinstance(raw, str):
        return None
    signed_in = accounts.signed_in(session, raw, now=now)
    if signed_in is not None:
        request.state.developer_id = signed_in.developer.id
    return signed_in


WebSignedIn = Annotated[SignedIn | None, Depends(get_signed_in)]


def get_session_developer(
    request: Request, session: DbSession, signed_in: WebSignedIn
) -> Developer | None:
    """The one place that says who is signed in: on the hosted site the developer of the web
    session, unless it only opens "Your account"; in local mode the one chosen in the picker.
    No token is accepted yet."""
    if "authorization" in request.headers:
        return None
    if is_hosted(request):
        return signed_in.developer if signed_in and signed_in.opens_everything else None
    developer_id = get_current_developer_id(request)
    developer = session.get(Developer, developer_id) if developer_id is not None else None
    if developer is not None:
        request.state.developer_id = developer.id
    return developer


SessionDeveloper = Annotated[Developer | None, Depends(get_session_developer)]


@dataclass(frozen=True, slots=True)
class AccountHolder:
    """Whose data "Your account" downloads and deletes."""

    developer: Developer
    signed_in: SignedIn | None  # None in local mode: there are no accounts


def get_account_holder(developer: SessionDeveloper, signed_in: WebSignedIn) -> AccountHolder | None:
    """Who is signed in, for "Your account" only: also someone whose email Waystack refuses
    today, who opens no other page (#262)."""
    if signed_in is not None:
        return AccountHolder(signed_in.developer, signed_in)
    return AccountHolder(developer, None) if developer else None


SessionAccountHolder = Annotated[AccountHolder | None, Depends(get_account_holder)]


def signed_out(request: Request) -> HTTPException:
    """What an address outside the JSON API answers without a developer: the start page."""
    if "authorization" not in request.headers:  # else it says nothing of the cookie
        forget_developer(request)
    return HTTPException(status.HTTP_303_SEE_OTHER, headers={"Location": "/"})


def require_account_holder(request: Request, holder: SessionAccountHolder) -> AccountHolder:
    """Whose data the browser itself downloads; without anyone, it goes to the start page."""
    if holder is None:
        raise signed_out(request)
    return holder


CurrentAccountHolder = Annotated[AccountHolder, Depends(require_account_holder)]


def get_limits(request: Request) -> Limits:
    """The limits on what one roadmap can make the app pay for."""
    return request.app.state.limits


ConfiguredLimits = Annotated[Limits, Depends(get_limits)]


def own_allowance_use(
    request: Request, session: Session, developer: Developer
) -> list[AllowanceUse]:
    """How much of their AI allowance the signed-in developer has used; empty without one."""
    assert developer.id is not None  # a stored developer
    ledger: Ledger = request.app.state.ledger
    return ledger.allowance_use(session, developer.id)
