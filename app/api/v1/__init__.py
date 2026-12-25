"""The JSON API, version 1: the core capabilities over the same logic as the pages."""

from fastapi import APIRouter, Depends, FastAPI

from app.api.v1 import (
    activation,
    enrichment,
    evidence,
    free_text_goals,
    gap_changes,
    github_import,
    goals,
    market,
    paths,
    product_needs,
    profile,
    profile_settings,
    roadmap_settings,
    your_account,
)
from app.api.v1.dependencies import api_account_holder, api_developer
from app.api.v1.openapi import document_api
from app.api.v1.problems import (
    API_PREFIX,
    INVALID_REQUEST,
    NOT_SIGNED_IN,
    install_problems,
    problem_responses,
)


def install_api(app: FastAPI) -> None:
    """Serve the JSON API under its prefix, with its error shape."""
    router = APIRouter(
        prefix=API_PREFIX,
        dependencies=[Depends(api_developer)],  # no route can forget it
        responses=problem_responses(NOT_SIGNED_IN, INVALID_REQUEST),
    )
    router.include_router(profile.router)
    router.include_router(profile_settings.router)
    router.include_router(github_import.router)
    router.include_router(goals.router)
    router.include_router(free_text_goals.router)
    router.include_router(roadmap_settings.router)
    router.include_router(market.router)
    router.include_router(product_needs.router)
    router.include_router(paths.router)
    router.include_router(gap_changes.router)
    router.include_router(enrichment.router)
    router.include_router(evidence.router)
    router.include_router(activation.router)
    app.include_router(router)
    # Its own dependency: it lets in people who may open nothing else (#262).
    app.include_router(
        your_account.router,
        prefix=API_PREFIX,
        dependencies=[Depends(api_account_holder)],
        responses=problem_responses(NOT_SIGNED_IN, INVALID_REQUEST),
    )
    install_problems(app)
    document_api(app)
