"""The JSON API, version 1: the core capabilities over the same logic as the pages."""

from fastapi import APIRouter, FastAPI

from app.api.v1 import activation, enrichment, evidence, gap_changes, goals, paths, profile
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
        prefix=API_PREFIX, responses=problem_responses(NOT_SIGNED_IN, INVALID_REQUEST)
    )
    router.include_router(profile.router)
    router.include_router(goals.router)
    router.include_router(paths.router)
    router.include_router(gap_changes.router)
    router.include_router(enrichment.router)
    router.include_router(evidence.router)
    router.include_router(activation.router)
    app.include_router(router)
    install_problems(app)
    document_api(app)
