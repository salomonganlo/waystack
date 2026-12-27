"""What the AI-backed routes of the JSON API share: the AI bound to the API's developer, and
how an answer says that the AI failed or that another model than the preferred one answered.
"""

from typing import Annotated, Self

from fastapi import Depends, Request
from pydantic import BaseModel, Field

from app.agent.evidence_review import ReviewerContext
from app.agent.graph import PlannerContext
from app.agent.market import MarketContext
from app.agent.path_enrichment import EnricherContext
from app.api.v1.dependencies import ApiDeveloper
from app.api.v1.paths import AiUnavailable
from app.config import ModelChoice
from app.llm.asking import ask_for
from app.llm.factory import ChatModels
from app.llm.failures import AIResult, model_switch_notice
from app.llm.switches import recorded_switches
from app.llm.tavily import ReadLink, SearchPosts, SearchResources
from app.web import (
    ConfiguredModels,
    GoalTemplates,
    Graph,
    get_link_reader,
    get_llm_deadline_seconds,
    get_market_search,
    get_resource_search,
)


async def api_chat_models(developer: ApiDeveloper, chat_models: ConfiguredModels) -> ChatModels:
    """The configured models in this request's order: the developer's preferred model first. Its
    model switches are the request's own (`app.llm.switches`), not its state.

    Every AI-backed request comes through here, so its paid calls are the developer's from here
    on. `async`, because a thread could not set that for the route; it reads only loaded data."""
    assert developer.id is not None  # a stored developer
    ask_for(developer.id)
    return chat_models.preferring(developer.preferred_model)


ApiChatModels = Annotated[ChatModels, Depends(api_chat_models)]
Deadline = Annotated[float, Depends(get_llm_deadline_seconds)]
MarketSearch = Annotated[SearchPosts | None, Depends(get_market_search)]


def api_planner(
    chat_models: ApiChatModels, graph: Graph, goal_templates: GoalTemplates, deadline: Deadline
) -> PlannerContext:
    return PlannerContext(
        chat_models=chat_models,
        skill_graph=graph,
        goal_templates=goal_templates,
        deadline_seconds=deadline,
    )


def api_marketer(
    request: Request,
    chat_models: ApiChatModels,
    search: MarketSearch,
    deadline: Deadline,
) -> MarketContext:
    return MarketContext(
        search=search,
        chat_models=chat_models,
        search_timeout_seconds=request.app.state.tavily_timeout_seconds,
        deadline_seconds=deadline,
        min_score=request.app.state.market_min_score,
    )


def api_enricher(
    request: Request,
    chat_models: ApiChatModels,
    search: Annotated[SearchResources | None, Depends(get_resource_search)],
    deadline: Deadline,
) -> EnricherContext:
    return EnricherContext(
        chat_models=chat_models,
        search=search,
        search_timeout_seconds=request.app.state.tavily_timeout_seconds,
        deadline_seconds=deadline,
    )


def api_reviewer(
    request: Request,
    chat_models: ApiChatModels,
    read_link: Annotated[ReadLink | None, Depends(get_link_reader)],
    deadline: Deadline,
) -> ReviewerContext:
    return ReviewerContext(
        chat_models=chat_models,
        read_link=read_link,
        link_timeout_seconds=request.app.state.tavily_timeout_seconds,
        deadline_seconds=deadline,
    )


ApiPlanner = Annotated[PlannerContext, Depends(api_planner)]
ApiMarketer = Annotated[MarketContext, Depends(api_marketer)]
ApiEnricher = Annotated[EnricherContext, Depends(api_enricher)]
ApiReviewer = Annotated[ReviewerContext, Depends(api_reviewer)]


class ChatModelOut(BaseModel):
    """A configured chat model."""

    name: str = Field(description="What to send to prefer it.", examples=["openai:gpt-x"])
    label: str = Field(description="As the website shows it.", examples=["OpenAI · gpt-x"])

    @classmethod
    def of(cls, choice: ModelChoice) -> Self:
        return cls(name=choice.name, label=choice.label)


class ModelSwitchOut(BaseModel):
    """The first model asked (the preferred one, if any) failed, and another answered."""

    first: ChatModelOut
    reason: str = Field(description="Why the first model failed, in words fit to show.")
    answered_by: ChatModelOut
    message: str = Field(description="All of it in words.")


class AiAnswer(BaseModel):
    """How the AI took part in an answer. Both parts are to be shown to the developer."""

    ai_unavailable: AiUnavailable | None = Field(
        description="Set when an AI or search call failed: all or part of the answer is a"
        " fixed fallback."
    )
    model_switch: ModelSwitchOut | None = Field(
        description="Set when another model than the first one asked answered."
    )


def ai_unavailable(result: AIResult[object]) -> AiUnavailable | None:
    return None if result.ai_available else AiUnavailable(reason=result.reason)


def model_switch() -> ModelSwitchOut | None:
    """This request's model switch, if any, once its AI calls are done."""
    switches = recorded_switches()
    if not switches:
        return None
    switch = switches[0]
    return ModelSwitchOut(
        first=ChatModelOut.of(switch.first),
        reason=switch.reason,
        answered_by=ChatModelOut.of(switch.answered_by),
        message=model_switch_notice(switch),
    )
