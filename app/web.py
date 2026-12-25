"""Shared web plumbing: templates and the request-scoped dependencies."""

from collections.abc import Iterator
from datetime import date
from typing import Annotated

from fastapi import Depends, HTTPException, Path, Request, status
from fastapi.templating import Jinja2Templates
from sqlalchemy import Engine
from sqlmodel import Session

from app.agent.evidence_review import ReviewerContext
from app.agent.graph import PlannerContext
from app.agent.market import MarketContext
from app.agent.path_enrichment import EnricherContext
from app.config import PROJECT_ROOT
from app.csrf import SESSION_TOKEN_KEY, csrf_context
from app.domain.domains import DOMAINS
from app.domain.evidence import MAX_AI_USE
from app.domain.goal_templates import GoalTemplate
from app.domain.limits import Limits
from app.domain.skill_graph import SkillGraph
from app.github import GitHubClient
from app.htmx import is_htmx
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


templates = Jinja2Templates(
    directory=PROJECT_ROOT / "app" / "templates",
    context_processors=[csrf_context, model_switch_context, domain_context],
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


# A row id in a URL: one a Postgres INTEGER can hold, so a huge one is refused (422), not a 500.
MAX_ROW_ID = 2**31 - 1
RowId = Annotated[int, Path(ge=1, le=MAX_ROW_ID)]
DbSession = Annotated[Session, Depends(get_session)]
Graph = Annotated[SkillGraph, Depends(get_skill_graph)]
GoalTemplates = Annotated[dict[str, GoalTemplate], Depends(get_goal_templates)]
GitHub = Annotated[GitHubClient, Depends(get_github_client)]
Today = Annotated[date, Depends(get_today)]


SESSION_KEY = "developer_id"


def get_current_developer_id(request: Request) -> int | None:
    developer_id = request.session.get(SESSION_KEY)
    return developer_id if isinstance(developer_id, int) else None


def forget_developer(request: Request) -> None:
    """Take everything about the signed-in developer out of the session, pending notices
    included: only its CSRF token stays, so a page still open can post (#207)."""
    for key in request.session.keys() - {SESSION_TOKEN_KEY}:
        del request.session[key]


def get_session_developer(request: Request, session: DbSession) -> Developer | None:
    """The developer chosen in the picker, as the signed session cookie names them."""
    developer_id = get_current_developer_id(request)
    return session.get(Developer, developer_id) if developer_id is not None else None


SessionDeveloper = Annotated[Developer | None, Depends(get_session_developer)]


def require_developer(request: Request, developer: SessionDeveloper) -> Developer:
    """The developer chosen in the picker; without one, back to the picker."""
    if developer is None:
        request.session.clear()
        raise HTTPException(status.HTTP_303_SEE_OTHER, headers={"Location": "/"})
    return developer


CurrentDeveloper = Annotated[Developer, Depends(require_developer)]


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
