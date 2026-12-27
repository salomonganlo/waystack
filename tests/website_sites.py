"""The sites that the website's browser tests need besides the plain app (`frontend/e2e/`):

    uv run python -m tests.website_sites

One server on 127.0.0.1:8012, over HTTPS with a certificate of its own, as the hosted site's cookie
needs. It answers by the name it is asked under:

- `waystack.example.com`: the hosted site;
- `auth.example.com`: its invented sign-in service, with the pages a person sees there;
- `down.example.com`: a hosted site whose sign-in service does not answer;
- `127.0.0.1`: local mode with an invented job market and AI;
- `localhost`: the same without a search key.

All of them show the built website. Nothing here reaches the network, and every database
is new and goes with the server. A request can move the clock with the header `X-Test-Later`.
"""

import asyncio
import tempfile
from collections.abc import AsyncGenerator, Mapping
from contextlib import AsyncExitStack, asynccontextmanager
from datetime import UTC, date, datetime, timedelta
from html import escape
from ipaddress import ip_address
from pathlib import Path
from typing import Any

import httpx
import uvicorn
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID
from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, PlainTextResponse, RedirectResponse
from pydantic import SecretStr
from starlette.types import ASGIApp, Receive, Scope, Send

from app.config import ModelChoice
from app.domain.enrichment import ChangeSummary, StepText
from app.domain.goal_interpretation import GoalInterpretation, SuggestedTarget
from app.domain.product_needs import ProductNeedsAnswer
from app.llm.factory import ChatModels
from app.llm.tavily import SearchPosts
from app.main import create_app
from app.web import get_chat_models, get_market_search, get_now, get_resource_search, get_today
from tests.conftest import (
    FAKE_SESSION_KEY,
    FakeMarketSearch,
    FakePostReader,
    demand_readings,
    hiring_page_results,
    isolated_settings,
    job_post_results,
)
from tests.hosted import SITE_NAME, FakeSignInService, hosted_app

PORT = 8012
AUTH_NAME = "auth.example.com"
DOWN_NAME = "down.example.com"

GIT, FASTAPI, POSTGRESQL, DOCKER = 233, 430, 14, 13  # of the skill graph
DEMAND = {"Docker": 21, "Redis": 16}


# --- The invented sign-in service, as a person sees it --------------------------------------


class PersonalSignInService(FakeSignInService):
    """Misbehaves for one person only, so that tests can run side by side."""

    def _token(self, request: httpx.Request) -> httpx.Response:
        code = httpx.QueryParams(request.content.decode()).get("code", "")
        grant = self.grants.get(code)
        if grant and grant.claims["sub"].startswith("broken-"):
            return httpx.Response(500)
        return super()._token(request)

    def _management_api(self, request: httpx.Request) -> httpx.Response:
        if request.url.path.startswith("/api/users/stuck-"):
            return httpx.Response(500)
        return super()._management_api(request)


def sign_in_pages(service: FakeSignInService) -> FastAPI:
    app = FastAPI()

    @app.get("/oidc/auth", response_class=HTMLResponse)
    def ask(request: Request) -> str:
        """Who is it? Anybody may say anything."""
        return f"""<!doctype html><title>Sign-in service</title><h1>Sign-in service</h1>
            <form action="/oidc/answer">
            <input type="hidden" name="asked" value="{escape(str(request.url))}">
            <label>Person <input name="sub"></label>
            <label>Email <input name="email"></label>
            <label><input type="checkbox" name="unverified"> Not verified</label>
            <button>Continue</button> <button name="cancel" value="1">Cancel</button></form>"""

    @app.get("/oidc/answer")
    def answer(
        asked: str, sub: str = "", email: str = "", unverified: str = "", cancel: str = ""
    ) -> RedirectResponse:
        claims: Mapping[str, Any] = {
            "sub": sub,
            "name": "Ada Example",
            "email": email,
            "email_verified": not unverified,
        }
        back = httpx.URL(service.authorize(asked, claims))
        if cancel:
            back = back.copy_remove_param("code").copy_set_param("error", "access_denied")
        return RedirectResponse(str(back), 303)

    @app.get("/oidc/session/end")
    def end(post_logout_redirect_uri: str) -> RedirectResponse:
        return RedirectResponse(post_logout_redirect_uri, 303)

    return app


# --- The sites ------------------------------------------------------------------------------


def later(request: Request) -> timedelta:
    """How far the test has moved the clock: `X-Test-Later: 11 minutes` or `40 days`."""
    count, _, unit = request.headers.get("x-test-later", "0 days").partition(" ")
    return timedelta(**{unit: int(count)})


def moved_now(request: Request) -> datetime:
    return datetime.now(UTC) + later(request)


def moved_today(request: Request) -> date:
    return date.today() + later(request)


def local_app(folder: Path, name: str, **settings: Any) -> FastAPI:
    app = create_app(
        isolated_settings(
            database_url=f"sqlite:///{folder / name}.db",
            session_secret=SecretStr(FAKE_SESSION_KEY),
            **settings,
        ),
    )
    app.dependency_overrides[get_today] = moved_today
    app.dependency_overrides[get_resource_search] = lambda: None
    return app


def invented_ai() -> ChatModels:
    model = FakePostReader(
        by_post=demand_readings(26, DEMAND),
        answers=[
            ProductNeedsAnswer(needs=["Docker", "PostgreSQL", "Stripe"]),
            StepText(
                objective="Use it in a small project.",
                checkpoint="Build one thing with it.",
                why_now="The next steps need it.",
                ai_tip="Ask your assistant to review it.",
            ),
            ChangeSummary(summary="Your path has a new order."),
        ],
        by_prompt={
            "astronomer": GoalInterpretation(
                targets=[SuggestedTarget(custom_skill="Telescopes", level="Beginner")]
            ),
            "booking app": GoalInterpretation(
                targets=[
                    SuggestedTarget(skill_id=skill, level="Intermediate", priority=priority)
                    for priority, skill in enumerate((GIT, FASTAPI, POSTGRESQL, DOCKER), 1)
                ]
            ),
        },
    )
    choices = tuple(ModelChoice(provider="openai", model=f"gpt-{letter}") for letter in "xy")
    return ChatModels((model, model), choices=choices)


def app_with_ai(folder: Path, name: str, search: SearchPosts | None) -> FastAPI:
    app = local_app(folder, name)
    models = invented_ai()
    app.dependency_overrides[get_market_search] = lambda: search
    app.dependency_overrides[get_chat_models] = lambda: models
    return app


def job_market() -> FakeMarketSearch:
    """It fails for the domain "gaming" and for the company "Nocturne"."""
    return FakeMarketSearch(
        job_post_results(26, DEMAND),
        by_query={"CareLink": hiring_page_results("CareLink", 2, ["Docker"])},
        errors_by_query={name: httpx.ConnectError("down") for name in ("gaming", "Nocturne")},
    )


def all_sites(folder: Path) -> dict[str, FastAPI]:
    service = PersonalSignInService()
    hosted = hosted_app(f"sqlite:///{folder / 'hosted.db'}", service)
    hosted.dependency_overrides[get_now] = moved_now
    down = hosted_app(
        f"sqlite:///{folder / 'down.db'}",
        FakeSignInService(site=f"https://{DOWN_NAME}", up=False),
        allowed_hosts=DOWN_NAME,
        public_url=f"https://{DOWN_NAME}",
    )
    return {
        SITE_NAME: hosted,
        AUTH_NAME: sign_in_pages(service),
        DOWN_NAME: down,
        "127.0.0.1": app_with_ai(folder, "with-market", job_market()),
        "localhost": app_with_ai(folder, "without-search", None),
    }


def by_name(sites: Mapping[str, FastAPI]) -> ASGIApp:
    """One app that answers for all of them."""

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncGenerator[None]:
        async with AsyncExitStack[bool | None]() as started:
            for site in sites.values():
                await started.enter_async_context(site.router.lifespan_context(site))
            yield

    outer = FastAPI(lifespan=lifespan)

    async def answer(scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "lifespan":
            await outer(scope, receive, send)
            return
        host = dict(scope["headers"]).get(b"host", b"").decode()
        site = sites.get(host.partition(":")[0])
        await (site or PlainTextResponse("No such site", 404))(scope, receive, send)

    return answer


# --- HTTPS ----------------------------------------------------------------------------------


def write_certificate(folder: Path) -> tuple[Path, Path]:
    """A key and a certificate that nobody trusts: the browser is told not to mind."""
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, SITE_NAME)])
    names = [x509.DNSName(n) for n in (SITE_NAME, AUTH_NAME, DOWN_NAME, "localhost")]
    now = datetime.now(UTC)
    certificate = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(days=1))
        .not_valid_after(now + timedelta(days=1))
        .add_extension(
            x509.SubjectAlternativeName([*names, x509.IPAddress(ip_address("127.0.0.1"))]),
            critical=False,
        )
        .sign(key, hashes.SHA256())
    )
    key_file, certificate_file = folder / "key.pem", folder / "certificate.pem"
    key_file.write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )
    certificate_file.write_bytes(certificate.public_bytes(serialization.Encoding.PEM))
    return key_file, certificate_file


def main() -> None:
    with tempfile.TemporaryDirectory() as made:
        folder = Path(made)
        key_file, certificate_file = write_certificate(folder)
        server = uvicorn.Server(
            uvicorn.Config(
                by_name(all_sites(folder)),
                host="127.0.0.1",
                port=PORT,
                ssl_keyfile=key_file,
                ssl_certfile=certificate_file,
                log_level="warning",
            )
        )
        asyncio.run(server.serve())


if __name__ == "__main__":
    main()
