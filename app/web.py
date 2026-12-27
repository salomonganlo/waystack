"""Shared web plumbing: templates and the request-scoped dependencies."""

from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, date, datetime
from typing import Annotated

from fastapi import Depends, HTTPException, Path, Request, status
from fastapi.responses import RedirectResponse
from fastapi.templating import Jinja2Templates
from sqlalchemy import Engine
from sqlmodel import Session

from app import accounts
from app.accounts import SignedIn
from app.agent.evidence_review import ReviewerContext
from app.agent.graph import PlannerContext
from app.agent.market import MarketContext
from app.agent.path_enrichment import EnricherContext
from app.auth.sign_in import SignIn
from app.config import PROJECT_ROOT, AppMode
from app.csrf import SESSION_TOKEN_KEY, csrf_context
from app.domain.budget import AllowanceUse
from app.domain.domains import DOMAINS
from app.domain.evidence import MAX_AI_USE
from app.domain.goal_templates import GoalTemplate
from app.domain.limits import Limits
from app.domain.skill_graph import SkillGraph
from app.github import GitHubClient
from app.htmx import is_htmx
from app.kept_usage import Fingerprints
from app.ledger import Ledger
from app.llm.asking import ask_for
from app.llm.factory import ChatModels
from app.llm.failures import model_switch_notice
from app.llm.switches import recorded_switches
from app.llm.tavily import ReadLink, SearchPosts, SearchResources
from app.models import Developer
from app.roadmaps import Roadmaps

_SWITCH_FLASH_KEY = "model_switch_flash"


def flash_model_switch(request: Request) -> None:
    """Carry this request's model switch notice across a redirect: kept in the session, shown
    by the next page that renders and then cleared (#99). Never stored on a roadmap (D23)."""
    switches = recorded_switches()
    if switches:
        request.session[_SWITCH_FLASH_KEY] = model_switch_notice(switches[0])


def model_switch_context(request: Request) -> dict[str, object]:
    """Template context processor: the request's model switch notice, if a model other than
    the first of its order answered, else the one flashed by the request that redirected here.
    `model_switch_oob`: an HTMX response swaps it into the notice slot. Never stored: it
    reads only what AI calls recorded, once."""
    switches = recorded_switches()
    flashed = request.session.pop(_SWITCH_FLASH_KEY, None)
    text = model_switch_notice(switches[0]) if switches else flashed
    return {
        "model_switch": text,
        "model_switch_oob": bool(text and is_htmx(request)),
    }


def domain_context(request: Request) -> dict[str, object]:
    """The fixed domain list, which every domain field offers, and the evidence form's
    limit on the AI-use answer."""
    return {"domain_choices": DOMAINS, "max_ai_use": MAX_AI_USE}


def is_hosted(request: Request) -> bool:
    return request.app.state.app_mode is AppMode.HOSTED


def mode_context(request: Request) -> dict[str, bool]:
    """Whether this is the hosted site, where people sign out instead of switching developer."""
    return {"hosted": is_hosted(request)}


templates = Jinja2Templates(
    directory=PROJECT_ROOT / "app" / "templates",
    context_processors=[csrf_context, model_switch_context, domain_context, mode_context],
)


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
TO_WEBSITE_KEY = "to_website"  # signed out on the React website: the start page leads there once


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


def signed_out(request: Request, *, forget: bool = True) -> HTTPException:
    """What a page answers without a developer: back to the start page or the picker."""
    if forget and "authorization" not in request.headers:  # else it says nothing of the cookie
        forget_developer(request)
    if is_hosted(request) and is_htmx(request):
        # Leave the page: htmx would follow a redirect and put the start page inside it.
        return HTTPException(status.HTTP_401_UNAUTHORIZED, headers={"HX-Redirect": "/"})
    return HTTPException(status.HTTP_303_SEE_OTHER, headers={"Location": "/"})


def require_developer(
    request: Request, developer: SessionDeveloper, signed_in: WebSignedIn
) -> Developer:
    """The signed-in developer; without one, back to the start page or the picker."""
    if developer is None:
        # A session that only opens "Your account" stays: the start page leads there.
        raise signed_out(request, forget=signed_in is None)
    return developer


CurrentDeveloper = Annotated[Developer, Depends(require_developer)]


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


def require_account_holder(request: Request, holder: SessionAccountHolder) -> AccountHolder:
    if holder is None:
        raise signed_out(request)
    return holder


CurrentAccountHolder = Annotated[AccountHolder, Depends(require_account_holder)]


def get_limits(request: Request) -> Limits:
    """The limits on what one roadmap can make the app pay for."""
    return request.app.state.limits


ConfiguredLimits = Annotated[Limits, Depends(get_limits)]


def get_roadmaps(
    session: DbSession,
    graph: Graph,
    developer: CurrentDeveloper,
    limits: ConfiguredLimits,
) -> Roadmaps:
    """The roadmap module bound to the signed-in developer, on the request's session."""
    return Roadmaps(session, graph, developer, limits)


CurrentRoadmaps = Annotated[Roadmaps, Depends(get_roadmaps)]


def own_allowance_use(
    request: Request, session: Session, developer: Developer
) -> list[AllowanceUse]:
    """How much of their AI allowance the signed-in developer has used; empty without one."""
    assert developer.id is not None  # a stored developer
    ledger: Ledger = request.app.state.ledger
    return ledger.allowance_use(session, developer.id)


def open_home(session: Session, graph: SkillGraph, developer: Developer) -> RedirectResponse:
    """To the developer's active roadmap, else their skill profile."""
    active = Roadmaps(session, graph, developer).active()
    home = "/profile" if active is None else f"/roadmaps/{active.id}"
    return RedirectResponse(home, status_code=status.HTTP_303_SEE_OTHER)


async def get_request_chat_models(
    developer: CurrentDeveloper,
    chat_models: Annotated[ChatModels, Depends(get_chat_models)],
) -> ChatModels:
    """The configured models in this request's order: the developer's preferred model
    first. Its model switches are the request's own (`app.llm.switches`), not its state.

    Every AI-backed request comes through here, so its paid calls are the developer's from here
    on. `async`, because a thread could not set that for the route; it reads only loaded data."""
    assert developer.id is not None  # a stored developer
    ask_for(developer.id)
    return chat_models.preferring(developer.preferred_model)


RequestChatModels = Annotated[ChatModels, Depends(get_request_chat_models)]


def get_planner_context(
    chat_models: RequestChatModels,
    skill_graph: Annotated[SkillGraph, Depends(get_skill_graph)],
    goal_templates: Annotated[dict[str, GoalTemplate], Depends(get_goal_templates)],
    deadline_seconds: Annotated[float, Depends(get_llm_deadline_seconds)],
) -> PlannerContext:
    return PlannerContext(
        chat_models=chat_models,
        skill_graph=skill_graph,
        goal_templates=goal_templates,
        deadline_seconds=deadline_seconds,
    )


def get_reviewer_context(
    request: Request,
    chat_models: RequestChatModels,
    read_link: Annotated[ReadLink | None, Depends(get_link_reader)],
    deadline_seconds: Annotated[float, Depends(get_llm_deadline_seconds)],
) -> ReviewerContext:
    return ReviewerContext(
        chat_models=chat_models,
        read_link=read_link,
        link_timeout_seconds=request.app.state.tavily_timeout_seconds,
        deadline_seconds=deadline_seconds,
    )


def get_enricher_context(
    request: Request,
    chat_models: RequestChatModels,
    search: Annotated[SearchResources | None, Depends(get_resource_search)],
    deadline_seconds: Annotated[float, Depends(get_llm_deadline_seconds)],
) -> EnricherContext:
    return EnricherContext(
        chat_models=chat_models,
        search=search,
        search_timeout_seconds=request.app.state.tavily_timeout_seconds,
        deadline_seconds=deadline_seconds,
    )


def get_market_context(
    request: Request,
    chat_models: RequestChatModels,
    search: Annotated[SearchPosts | None, Depends(get_market_search)],
    deadline_seconds: Annotated[float, Depends(get_llm_deadline_seconds)],
) -> MarketContext:
    return MarketContext(
        search=search,
        chat_models=chat_models,
        search_timeout_seconds=request.app.state.tavily_timeout_seconds,
        deadline_seconds=deadline_seconds,
        min_score=request.app.state.market_min_score,
    )


Planner = Annotated[PlannerContext, Depends(get_planner_context)]
Reviewer = Annotated[ReviewerContext, Depends(get_reviewer_context)]
Enricher = Annotated[EnricherContext, Depends(get_enricher_context)]
Marketer = Annotated[MarketContext, Depends(get_market_context)]
