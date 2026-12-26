"""The React website, served at `/app` from its build (`frontend/dist`) next to the pages (#298).

The website finds its own page for any address under `/app`, so a browser that opens one gets
`index.html`. The app starts without a build, and then `/app` says how to make one.
"""

from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException, Response, status

from app.config import PROJECT_ROOT

WEBSITE_PATH = "/app"
ASSETS_PATH = f"{WEBSITE_PATH}/assets"
"""Files named by a hash of their content: a new build gives a changed file another name."""
WEBSITE_BUILD = PROJECT_ROOT / "frontend" / "dist"

NOT_BUILT = (
    "The new website is not built. Run `make website`, or `make dev` and open the address it"
    " prints. The current pages are at /."
)


def website(build: Path) -> APIRouter:
    """The routes that serve the website from the folder `build`."""

    def require_build() -> None:
        if not (build / "index.html").is_file():
            raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, NOT_BUILT)

    def check_each_time(response: Response) -> None:
        response.headers["Cache-Control"] = "no-cache"

    def keep(response: Response) -> None:  # not on a 404: an error drops these headers
        response.headers["Cache-Control"] = "public, max-age=31536000, immutable"

    router = APIRouter(dependencies=[Depends(require_build)])
    pages = APIRouter(dependencies=[Depends(check_each_time)])
    assets = APIRouter(dependencies=[Depends(keep)])
    # `require_build` checks the folder at each request instead: it can be built meanwhile.
    pages.frontend(WEBSITE_PATH, directory=build, fallback="index.html", check_dir=False)
    # The longer path wins. A missing file is a 404 here, never the website in its place.
    assets.frontend(ASSETS_PATH, directory=build / "assets", fallback=None, check_dir=False)
    router.include_router(pages)
    router.include_router(assets)
    return router
