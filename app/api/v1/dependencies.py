"""Who calls the JSON API, and what is bound to them.

`api_developer` is the one place that says who the developer is. Accounts (#260) replace
its body and its security scheme with a token check; no route changes.
"""

from typing import Annotated

from fastapi import Depends, Security
from fastapi.security import APIKeyCookie

from app.api.v1.problems import NOT_FOUND, NOT_SIGNED_IN, ProblemError
from app.models import Developer, Roadmap
from app.roadmaps import Roadmaps
from app.web import DbSession, Graph, RowId, SessionDeveloper

session_cookie = APIKeyCookie(
    name="session",
    scheme_name="Session cookie",
    description=(
        "The signed cookie of the Waystack pages, set by choosing a developer there. Every"
        " write must also send the session's token in the `X-CSRF-Token` header; each page"
        ' holds it in `<meta name="csrf-token">`.'
    ),
    auto_error=False,
)


def api_developer(
    developer: SessionDeveloper, _cookie: Annotated[str | None, Security(session_cookie)]
) -> Developer:
    """The developer this request acts for; without one, 401."""
    if developer is None:
        raise ProblemError(
            NOT_SIGNED_IN,
            "Choose a developer on the Waystack home page first.",
            headers={"WWW-Authenticate": "APIKey"},
        )
    return developer


ApiDeveloper = Annotated[Developer, Depends(api_developer)]


def api_roadmaps(session: DbSession, graph: Graph, developer: ApiDeveloper) -> Roadmaps:
    """The roadmap module bound to the API's developer, on the request's session."""
    return Roadmaps(session, graph, developer)


ApiRoadmaps = Annotated[Roadmaps, Depends(api_roadmaps)]


def own_roadmap(roadmaps: ApiRoadmaps, roadmap_id: RowId) -> Roadmap:
    """The roadmap of the URL, if it is this developer's; any other ID is not found, even
    one that exists."""
    roadmap = roadmaps.find(roadmap_id)
    if roadmap is None:
        raise ProblemError(NOT_FOUND, "No such roadmap.")
    return roadmap


OwnRoadmap = Annotated[Roadmap, Depends(own_roadmap)]
