"""The React website, served at `/` from its build (`frontend/dist`).

Each address of a page answers `index.html`, which finds the page itself. An address that is no
page answers the same file with the status 404: it shows "Page not found". The app starts without
a build, and then the pages say how to make one.
"""

import logging
import re
from pathlib import Path
from typing import cast, get_args
from urllib.parse import quote

from fastapi import APIRouter, Depends, FastAPI, Request, status
from fastapi.responses import FileResponse, PlainTextResponse, RedirectResponse, Response
from starlette.exceptions import HTTPException

from app.api.accounts import Problem
from app.api.v1.problems import http_error
from app.api.v1.your_account import SignInAccountOutcome
from app.config import PROJECT_ROOT
from app.web import is_hosted

_NUMBER = re.compile(r"[0-9]+")

logger = logging.getLogger(__name__)

ASSETS_PATH = "/assets"
"""Files named by a hash of their content: a new build gives a changed file another name."""
WEBSITE_BUILD = PROJECT_ROOT / "frontend" / "dist"
FORMER_PATH = "/app"
"""Where the website was until it replaced the server's own pages (#304)."""

PAGES = (
    "/",
    "/profile",
    "/skill-map",
    "/roadmaps/new",
    "/roadmaps/{roadmap_id}",
    "/roadmaps/{roadmap_id}/versions/{number}",
    "/account",
    "/account-deleted/{outcome}",
    "/sign-in-problem/{name}",
)
"""The addresses that `frontend/src/**/routes.tsx` has a page for."""
DELETION_OUTCOMES = frozenset(
    outcome.replace(" ", "-") for outcome in get_args(SignInAccountOutcome)
)

NOT_BUILT = (
    "The website is not built yet. Run `make website` (it needs Node 24) and load this page again,"
    " or run `make dev` and open the address it prints. The JSON API works without it."
)


def install_website(app: FastAPI, build: Path) -> None:
    """Serve the website from the folder `build`. After the API, whose errors keep their shape."""
    index = build / "index.html"
    if not index.is_file():
        logger.warning(NOT_BUILT)

    def page(status_code: int = status.HTTP_200_OK) -> Response:
        if not index.is_file():  # looked at each time: it can be built meanwhile
            return PlainTextResponse(NOT_BUILT, status.HTTP_503_SERVICE_UNAVAILABLE)
        return FileResponse(index, status_code, headers={"Cache-Control": "no-cache"})

    def open_page(request: Request) -> Response:
        if not all(_names_a_page(request, *part) for part in request.path_params.items()):
            raise HTTPException(status.HTTP_404_NOT_FOUND)
        return page()

    router = APIRouter(include_in_schema=False)
    for address in PAGES:
        router.add_api_route(address, open_page, methods=["GET", "HEAD"])
    router.add_api_route(FORMER_PATH, open_former_address, methods=["GET", "HEAD"])
    router.add_api_route(FORMER_PATH + "/{path:path}", open_former_address, methods=["GET", "HEAD"])

    def built() -> None:
        if not (build / "assets").is_dir():  # else serving from it is a server error
            raise HTTPException(status.HTTP_404_NOT_FOUND)

    # A missing file is a 404, never the website in its place.
    assets = APIRouter(dependencies=[Depends(built), Depends(_keep)])
    assets.frontend(ASSETS_PATH, directory=build / "assets", fallback=None, check_dir=False)
    router.include_router(assets)
    app.include_router(router)

    async def answer(request: Request, exc: Exception) -> Response:
        error = cast(HTTPException, exc)
        if error.status_code == status.HTTP_404_NOT_FOUND and _opens_a_page(request):
            return page(status.HTTP_404_NOT_FOUND)
        return await http_error(request, error)

    app.add_exception_handler(HTTPException, answer)


def _names_a_page(request: Request, name: str, value: str) -> bool:
    """Whether the website has a page for this part of the address. Whose roadmap a number is,
    only the API says."""
    match name:
        case "outcome":
            return value in DELETION_OUTCOMES
        case "name":  # nobody signs in to local mode
            return is_hosted(request) and value in Problem
        case _:
            return _NUMBER.fullmatch(value) is not None


def _keep(response: Response) -> None:  # not on a 404: an error drops these headers
    response.headers["Cache-Control"] = "public, max-age=31536000, immutable"


def open_former_address(request: Request, path: str = "") -> Response:
    """The same page at its address now; the browser itself keeps the part after `#`."""
    # One slash: with two, or a backslash, the browser would go to another site.
    address = quote("/" + path.lstrip("/\\"))
    query = request.url.query
    return RedirectResponse(f"{address}?{query}" if query else address)


def _opens_a_page(request: Request) -> bool:
    """Whether a person opens this address in their browser: not a script, a file or the API."""
    return (
        request.method in ("GET", "HEAD")
        and "text/html" in request.headers.get("accept", "")
        and not f"{request.url.path}/".startswith(("/api/", f"{ASSETS_PATH}/"))
    )
