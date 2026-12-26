"""The React website, served at `/app` from its build (`frontend/dist`) next to the pages (#298).

The website finds its own page for any address under `/app`, so a browser that opens one gets
`index.html`. The app starts without a build, and then `/app` says how to make one.
"""

from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status

from app.config import PROJECT_ROOT

WEBSITE_PATH = "/app"
ASSETS_PATH = f"{WEBSITE_PATH}/assets/"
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

    def set_caching(request: Request, response: Response) -> None:
        forever = request.url.path.startswith(ASSETS_PATH)
        response.headers["Cache-Control"] = (
            "public, max-age=31536000, immutable" if forever else "no-cache"
        )

    router = APIRouter(dependencies=[Depends(require_build), Depends(set_caching)])
    # `require_build` checks the folder at each request instead: it can be built meanwhile.
    router.frontend(WEBSITE_PATH, directory=build, fallback="index.html", check_dir=False)
    return router
