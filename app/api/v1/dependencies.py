"""Who calls the JSON API, and what is bound to them.

`api_developer` answers 401 without one; who it is, is said in one place for the pages and the
API (`get_session_developer` in `app/web.py`).
"""

from typing import Annotated

from fastapi import Depends, Request, Security
from fastapi.security import APIKeyCookie

from app.api.v1.problems import NOT_FOUND, NOT_SIGNED_IN, ProblemError
from app.models import Developer, Roadmap
from app.roadmaps import Roadmaps
from app.web import (
    AccountHolder,
    ConfiguredLimits,
    DbSession,
    Graph,
    RowId,
    SessionAccountHolder,
    SessionDeveloper,
    is_hosted,
)

session_cookie = APIKeyCookie(
    name="session",
    scheme_name="session-cookie",
    description=(
        "The signed cookie of the Waystack pages, set by choosing a developer there, or on the"
        " hosted site by signing in (its name is then `__Host-session`); the browser sends it by"
        " itself. A request with an `Authorization` header is judged by that header alone, and"
        " no token is accepted yet."
    ),
    auto_error=False,
)


def _how_to_sign_in(request: Request) -> str:
    if "authorization" in request.headers:
        return "Access tokens are not accepted yet: send the session cookie alone."
    if is_hosted(request):
        return "Sign in on the Waystack website first."
    return "Choose a developer on the Waystack home page first."


def api_developer(
    request: Request,
    developer: SessionDeveloper,
    _cookie: Annotated[str | None, Security(session_cookie)],
) -> Developer:
    """The developer this request acts for; without one, 401."""
    if developer is None:
        raise _not_signed_in(request)
    return developer


ApiDeveloper = Annotated[Developer, Depends(api_developer)]


def _not_signed_in(request: Request) -> ProblemError:
    return ProblemError(
        NOT_SIGNED_IN, _how_to_sign_in(request), headers={"WWW-Authenticate": "APIKey"}
    )


def cookie_only(request: Request, _cookie: Annotated[str | None, Security(session_cookie)]) -> None:
    """For routes that answer without a developer, about the browser's session or to change it: a
    request with an `Authorization` header is judged by that alone (ADR 0006), so 401."""
    if "authorization" in request.headers:
        raise _not_signed_in(request)


def api_account_holder(
    request: Request,
    holder: SessionAccountHolder,
    _cookie: Annotated[str | None, Security(session_cookie)],
) -> AccountHolder:
    """Whose data this request downloads or deletes; without anyone, 401."""
    if holder is None:
        raise _not_signed_in(request)
    return holder


ApiAccountHolder = Annotated[AccountHolder, Depends(api_account_holder)]


def api_roadmaps(
    session: DbSession, graph: Graph, developer: ApiDeveloper, limits: ConfiguredLimits
) -> Roadmaps:
    """The roadmap module bound to the API's developer, on the request's session."""
    return Roadmaps(session, graph, developer, limits)


ApiRoadmaps = Annotated[Roadmaps, Depends(api_roadmaps)]


def own_roadmap(roadmaps: ApiRoadmaps, roadmap_id: RowId) -> Roadmap:
    """The roadmap of the URL, if it is this developer's; any other ID is not found, even
    one that exists."""
    roadmap = roadmaps.find(roadmap_id)
    if roadmap is None:
        raise ProblemError(NOT_FOUND, "No such roadmap.")
    return roadmap


OwnRoadmap = Annotated[Roadmap, Depends(own_roadmap)]
