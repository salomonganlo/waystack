"""What the JSON API's AI routes ask with: the contexts of the page routes, with the models
in the order of the API's own developer (`app.web` takes the developer from the pages)."""

from typing import Annotated

from fastapi import Depends, Request

from app.agent.evidence_review import ReviewerContext
from app.agent.path_enrichment import EnricherContext
from app.api.v1.dependencies import ApiDeveloper
from app.llm.factory import ChatModels
from app.llm.tavily import ReadLink, SearchResources
from app.web import (
    ConfiguredModels,
    get_enricher_context,
    get_link_reader,
    get_llm_deadline_seconds,
    get_resource_search,
    get_reviewer_context,
)


def api_chat_models(developer: ApiDeveloper, models: ConfiguredModels) -> ChatModels:
    """The configured models, the developer's preferred one first."""
    return models.preferring(developer.preferred_model)


ApiChatModels = Annotated[ChatModels, Depends(api_chat_models)]
DeadlineSeconds = Annotated[float, Depends(get_llm_deadline_seconds)]


def api_enricher(
    request: Request,
    models: ApiChatModels,
    search: Annotated[SearchResources | None, Depends(get_resource_search)],
    deadline_seconds: DeadlineSeconds,
) -> EnricherContext:
    return get_enricher_context(request, models, search, deadline_seconds)


def api_reviewer(
    request: Request,
    models: ApiChatModels,
    read_link: Annotated[ReadLink | None, Depends(get_link_reader)],
    deadline_seconds: DeadlineSeconds,
) -> ReviewerContext:
    return get_reviewer_context(request, models, read_link, deadline_seconds)


ApiEnricher = Annotated[EnricherContext, Depends(api_enricher)]
ApiReviewer = Annotated[ReviewerContext, Depends(api_reviewer)]
