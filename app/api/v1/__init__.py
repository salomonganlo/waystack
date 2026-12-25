"""The JSON API, version 1: the core capabilities over the same logic as the pages."""

from fastapi import APIRouter, FastAPI

from app.api.v1 import profile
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
    app.include_router(router)
    install_problems(app)
