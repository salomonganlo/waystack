"""The JSON API's one error shape: RFC 9457 problem details, for every error under its prefix.

A route raises `ProblemError` with a `ProblemKind`; the handlers installed here also turn
refused input, values the database cannot store, unknown routes and unexpected failures into
the same shape. Other addresses keep the framework's own answers.
"""

import logging
from collections import defaultdict
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from http import HTTPStatus
from typing import Any, cast

from fastapi import FastAPI, Request
from fastapi.exception_handlers import (
    http_exception_handler,
    request_validation_exception_handler,
)
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, PlainTextResponse, Response
from pydantic import BaseModel, Field
from sqlalchemy.exc import DataError
from starlette.exceptions import HTTPException

from app.csrf import InvalidCsrfToken

logger = logging.getLogger(__name__)

API_PREFIX = "/api/v1"
PROBLEM_JSON = "application/problem+json"


@dataclass(frozen=True, slots=True)
class ProblemKind:
    """A kind of error a client can act on: `name` ends its `type` URI and never changes."""

    name: str
    status: HTTPStatus
    title: str

    @property
    def type(self) -> str:
        return f"urn:waystack:problem:{self.name}"


NOT_SIGNED_IN = ProblemKind("not-signed-in", HTTPStatus.UNAUTHORIZED, "No developer is signed in")
INVALID_CSRF_TOKEN = ProblemKind(
    "invalid-csrf-token", HTTPStatus.FORBIDDEN, "Missing or invalid CSRF token"
)
UNREADABLE_BODY = ProblemKind(
    "unreadable-body", HTTPStatus.BAD_REQUEST, "The request body could not be read"
)
NOT_FOUND = ProblemKind("not-found", HTTPStatus.NOT_FOUND, "Not found")
INVALID_REQUEST = ProblemKind(
    "invalid-request", HTTPStatus.UNPROCESSABLE_ENTITY, "The request is not valid"
)
RECENT_SIGN_IN_NEEDED = ProblemKind(
    "recent-sign-in-needed", HTTPStatus.FORBIDDEN, "You have to sign in again first"
)
ASSISTANT_CONNECTED_AGAIN = ProblemKind(
    "assistant-connected-again", HTTPStatus.CONFLICT, "The assistant was connected again meanwhile"
)
WRITE_PROBLEMS = (UNREADABLE_BODY, INVALID_CSRF_TOKEN)
"""What every write can answer, before its route runs."""

PROFILE_CHANGED = ProblemKind(
    "profile-changed", HTTPStatus.CONFLICT, "The skill profile changed meanwhile"
)

ROADMAPS_CHANGED = ProblemKind(
    "roadmaps-changed", HTTPStatus.CONFLICT, "The roadmaps changed meanwhile"
)
GOAL_TEMPLATE_NEEDED = ProblemKind(
    "goal-template-needed", HTTPStatus.UNPROCESSABLE_ENTITY, "The goal needs a goal template"
)
NO_MARKET = ProblemKind(
    "no-market", HTTPStatus.NOT_FOUND, "The job market is not searched for this goal"
)
NO_PRODUCT_NEEDS = ProblemKind(
    "no-product-needs", HTTPStatus.NOT_FOUND, "This goal is not ordered by product needs"
)
TOO_MANY_TARGET_COMPANIES = ProblemKind(
    "too-many-target-companies", HTTPStatus.CONFLICT, "The roadmap has all its target companies"
)
STEP_ALREADY_DONE = ProblemKind(
    "step-already-done", HTTPStatus.CONFLICT, "The step is already done"
)
STALE_STEP = ProblemKind(
    "stale-step", HTTPStatus.CONFLICT, "The step is from an earlier path version"
)
REVIEW_RUNNING = ProblemKind(
    "review-running", HTTPStatus.CONFLICT, "Another review of the roadmap's evidence is running"
)
TOO_MANY_STEPS = ProblemKind(
    "too-many-steps", HTTPStatus.CONFLICT, "The path would grow past its step limit"
)
ENRICHMENT_RUNNING = ProblemKind(
    "enrichment-running", HTTPStatus.CONFLICT, "Another request is enriching the path"
)
ENRICHMENT_USED_UP = ProblemKind(
    "enrichment-used-up", HTTPStatus.CONFLICT, "The path version has no enrichment attempt left"
)


TOO_MANY_IMPORTS = ProblemKind(
    "too-many-imports", HTTPStatus.TOO_MANY_REQUESTS, "Too many GitHub imports in one hour"
)


class FieldError(BaseModel):
    """What is wrong with one part of the request."""

    location: str = Field(description="Where, as a dotted path.", examples=["body.level"])
    message: str = Field(description="What is wrong, in words.")


class Problem(BaseModel):
    """An error, as RFC 9457 problem details. Clients tell errors apart by `type`."""

    type: str = Field(
        description="A stable URI for the kind of error; `about:blank` when the status says it all."
    )
    title: str = Field(description="The kind of error in words; the same for every occurrence.")
    status: int = Field(description="The HTTP status code.")
    detail: str | None = Field(default=None, description="What happened this time, in words.")
    errors: list[FieldError] | None = Field(
        default=None, description="For `invalid-request`: each refused part of the request."
    )


class ProblemError(Exception):
    """Stops a request with a documented problem."""

    def __init__(
        self,
        kind: ProblemKind,
        detail: str,
        *,
        errors: Sequence[FieldError] | None = None,
        headers: Mapping[str, str] | None = None,
    ) -> None:
        super().__init__(detail)
        self.kind = kind
        self.detail = detail
        self.errors = errors
        self.headers = headers


def invalid(location: str, message: str) -> ProblemError:
    """The problem of one refused field."""
    error = FieldError(location=location, message=message)
    return ProblemError(INVALID_REQUEST, message, errors=[error])


def checked[T](location: str, check: Callable[[str], T], text: str) -> T:
    """`check(text)`, by a rule of the application logic; the message of its `ValueError` is the
    problem of the field."""
    try:
        return check(text)
    except ValueError as exc:
        raise invalid(location, str(exc)) from exc


def problem_responses(*kinds: ProblemKind) -> dict[int | str, dict[str, Any]]:
    """The OpenAPI `responses` of a route that can answer with these kinds of problem."""
    by_status: dict[int, list[ProblemKind]] = defaultdict(list)
    for kind in kinds:
        by_status[kind.status].append(kind)
    return {
        status: {
            "description": "; or ".join(kind.title for kind in same_status),
            "content": {
                PROBLEM_JSON: {
                    "schema": {"$ref": "#/components/schemas/Problem"},
                    "examples": {
                        kind.name: {
                            "value": {"type": kind.type, "title": kind.title, "status": status}
                        }
                        for kind in same_status
                    },
                }
            },
        }
        for status, same_status in by_status.items()
    }


def _response(problem: Problem, headers: Mapping[str, str] | None = None) -> JSONResponse:
    return JSONResponse(
        problem.model_dump(exclude_none=True),
        status_code=problem.status,
        headers=headers,
        media_type=PROBLEM_JSON,
    )


def _plain_problem(status: int) -> Problem:
    """A problem that says no more than its status."""
    return Problem(type="about:blank", title=HTTPStatus(status).phrase, status=status)


def _of_kind(kind: ProblemKind, detail: str, errors: Sequence[FieldError] | None = None) -> Problem:
    return Problem(
        type=kind.type,
        title=kind.title,
        status=kind.status,
        detail=detail,
        errors=list(errors) if errors else None,
    )


async def _problem_error(request: Request, exc: Exception) -> Response:
    error = cast(ProblemError, exc)
    return _response(_of_kind(error.kind, error.detail, error.errors), error.headers)


def problem_answer(kind: ProblemKind, detail: str) -> Response:
    """A problem for a handler to give: raising `ProblemError` there is too late."""
    return _response(_of_kind(kind, detail))


def is_api(request: Request) -> bool:
    path = request.url.path
    return path == API_PREFIX or path.startswith(f"{API_PREFIX}/")


async def http_error(request: Request, exc: Exception) -> Response:
    error = cast(HTTPException, exc)
    if not is_api(request):
        return await http_exception_handler(request, error)
    if isinstance(error, InvalidCsrfToken):
        return _response(_of_kind(INVALID_CSRF_TOKEN, error.detail))
    if error.status_code == HTTPStatus.BAD_REQUEST:  # raised only while reading the body
        return _response(_of_kind(UNREADABLE_BODY, error.detail))
    return _response(_plain_problem(error.status_code), error.headers)


async def _invalid_request(request: Request, exc: Exception) -> Response:
    error = cast(RequestValidationError, exc)
    if not is_api(request):
        return await request_validation_exception_handler(request, error)
    errors = [
        FieldError(location=".".join(map(str, found["loc"])), message=found["msg"])
        for found in error.errors()
    ]
    return _response(_of_kind(INVALID_REQUEST, "Some values were refused: see errors.", errors))


async def _unstorable(request: Request, exc: Exception) -> Response:
    """Postgres refuses some values SQLite stores, such as a NUL character in text: a client
    error, not a 500. The value itself is neither shown nor logged."""
    logger.warning("The database refused a value: %s", type(cast(DataError, exc).orig).__name__)
    message = "A value in this request cannot be stored."
    if not is_api(request):
        return PlainTextResponse(message, HTTPStatus.UNPROCESSABLE_ENTITY)
    return _response(_of_kind(INVALID_REQUEST, message))


async def _unexpected_error(request: Request, exc: Exception) -> Response:
    """The server still logs and reports `exc`; the answer says nothing about it."""
    if not is_api(request):
        return PlainTextResponse("Internal Server Error", status_code=500)
    return _response(_plain_problem(HTTPStatus.INTERNAL_SERVER_ERROR))


def install_problems(app: FastAPI) -> None:
    """Answer the API's errors as problems."""
    app.add_exception_handler(ProblemError, _problem_error)
    app.add_exception_handler(HTTPException, http_error)
    app.add_exception_handler(RequestValidationError, _invalid_request)
    app.add_exception_handler(DataError, _unstorable)
    app.add_exception_handler(Exception, _unexpected_error)
