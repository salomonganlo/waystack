"""Application entry point: `uv run fastapi dev app/main.py`."""

import asyncio
import logging
import secrets
import sys
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from datetime import timedelta
from pathlib import Path

import httpx
from fastapi import Depends, FastAPI
from fastapi.staticfiles import StaticFiles
from sqlalchemy import Engine
from starlette.middleware.sessions import SessionMiddleware
from starlette.middleware.trustedhost import TrustedHostMiddleware

from app.account_deletion import SignInRemovals
from app.accounts import LONGEST_LIFETIME
from app.api import (
    accounts,
    developers,
    domains,
    enrichment,
    evidence,
    follow_ups,
    free_text_goals,
    gap_adjustments,
    github_import,
    market,
    product_needs,
    profile,
    progress,
    roadmaps,
    skill_map,
    target_companies,
    your_account,
)
from app.api.v1 import install_api
from app.auth.logto import LogtoUsers
from app.auth.sign_in import SignIn
from app.auth.tokens import IssuerKeys
from app.budget_warnings import WarningMeter
from app.config import PROJECT_ROOT, AppMode, Settings
from app.csrf import verify_csrf
from app.db import create_db_engine, earlier_file_notice
from app.domain.goal_templates import load_goal_templates
from app.domain.skill_graph import load_skill_graph
from app.error_reporting import init_error_reporting
from app.form_text import verify_form_text
from app.github import PublicGitHubClient
from app.hosting import (
    NeverStoredMiddleware,
    SecurityHeadersMiddleware,
    UnsafeConfiguration,
    check_startup,
    security_headers,
    served_hosts,
)
from app.kept_usage import Fingerprints
from app.ledger import Ledger, LedgerMeter
from app.llm.factory import build_chat_models
from app.llm.switches import SwitchScopeMiddleware
from app.llm.tavily import build_link_reader, build_market_search, build_resource_search
from app.logs import set_up_logs
from app.web import require_developer
from app.website import WEBSITE_BUILD, website

logger = logging.getLogger(__name__)

HOSTED_COOKIE = "__Host-session"
LOCAL_COOKIE_LIFETIME = timedelta(days=14)


def _session_key(settings: Settings) -> str:
    if settings.session_secret is not None:
        return settings.session_secret.get_secret_value()
    logger.warning("SESSION_SECRET is not set: using a random key until the server restarts")
    return secrets.token_urlsafe(32)


def _github_client(settings: Settings, http: httpx.AsyncClient) -> PublicGitHubClient:
    token = settings.github_token
    return PublicGitHubClient(
        http,
        api_url=settings.github_api_url,
        raw_url=settings.github_raw_url,
        token=token.get_secret_value() if token else None,
    )


@asynccontextmanager
async def _sign_in_service(
    settings: Settings, engine: Engine, transport: httpx.AsyncBaseTransport | None
) -> AsyncGenerator[tuple[SignIn, SignInRemovals] | tuple[None, None]]:
    """The hosted site's sign-in service, and what deletes people there, which also tries again
    in the background; neither in local mode."""
    secret, app_secret = settings.oidc_client_secret, settings.logto_management_app_secret
    if settings.app_mode is AppMode.LOCAL:
        yield None, None
        return
    # `check_startup` refuses a hosted site without them.
    assert settings.oidc_issuer and settings.oidc_client_id and secret and settings.public_url
    assert settings.logto_management_app_id and app_secret
    # A client of its own: it adds nothing of another service to these requests.
    async with httpx.AsyncClient(transport=transport) as http:
        keys = IssuerKeys(settings.oidc_issuer, http)
        users = LogtoUsers(
            keys,
            http,
            app_id=settings.logto_management_app_id,
            app_secret=app_secret.get_secret_value(),
        )
        removals = SignInRemovals(engine, users)
        trying_again = asyncio.create_task(removals.run())
        try:
            sign_in = SignIn(
                keys,
                http,
                client_id=settings.oidc_client_id,
                client_secret=secret.get_secret_value(),
                public_url=settings.public_url,
            )
            yield sign_in, removals
        finally:
            trying_again.cancel()
            await asyncio.wait({trying_again})
            await keys.aclose()


def create_app(
    settings: Settings | None = None,
    *,
    sign_in_transport: httpx.AsyncBaseTransport | None = None,
    website_build: Path = WEBSITE_BUILD,
) -> FastAPI:
    """The app. `sign_in_transport` carries the requests to the sign-in service: tests give one
    that answers itself. `website_build` is the folder of the built React website."""
    set_up_logs()
    settings = settings or Settings()
    check_startup(settings)
    hosted = settings.app_mode is AppMode.HOSTED

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncGenerator[None]:
        init_error_reporting(settings)
        if notice := earlier_file_notice(settings):
            logger.warning(notice)
        app.state.skill_graph = load_skill_graph(settings.skill_graph_path)
        app.state.goal_templates = load_goal_templates(
            settings.goal_templates_path, app.state.skill_graph
        )
        app.state.engine = create_db_engine(
            settings.database_url, settings.database_busy_timeout_seconds
        )
        ledger = app.state.ledger = Ledger(app.state.engine, settings.budget)
        meter = WarningMeter(LedgerMeter(ledger), ledger)
        app.state.chat_models = build_chat_models(settings, meter=meter)
        app.state.limits = settings.limits
        app.state.llm_deadline_seconds = settings.llm_deadline_seconds
        app.state.link_reader = build_link_reader(settings, meter)
        app.state.resource_search = build_resource_search(settings, meter)
        app.state.market_search = build_market_search(settings, meter)
        app.state.market_min_score = settings.market_min_score
        app.state.tavily_timeout_seconds = settings.tavily_timeout_seconds
        try:
            async with (
                httpx.AsyncClient(timeout=settings.github_timeout_seconds) as http,
                _sign_in_service(settings, app.state.engine, sign_in_transport) as (
                    sign_in,
                    removals,
                ),
            ):
                app.state.github_client = _github_client(settings, http)
                app.state.github_imports_per_hour = (
                    settings.github_imports_per_hour if hosted else None
                )
                app.state.sign_in = sign_in
                app.state.sign_in_removals = removals
                yield
        finally:
            await meter.finish()
            app.state.engine.dispose()

    app = FastAPI(
        title="Waystack",
        lifespan=lifespan,
        dependencies=[Depends(verify_form_text), Depends(verify_csrf)],
        # Without a schema there is no /docs or /redoc either: they are not public.
        openapi_url=None if hosted else "/openapi.json",
    )
    session_key = _session_key(settings)
    app.state.email_fingerprints = Fingerprints.from_secret(session_key) if hosted else None
    app.state.app_mode = settings.app_mode
    app.add_middleware(SwitchScopeMiddleware)
    app.add_middleware(
        SessionMiddleware,
        secret_key=session_key,
        # `__Host-`: browsers take it only when Secure, for `/` and this very host, so no other
        # address of the domain can set it.
        session_cookie=HOSTED_COOKIE if hosted else "session",
        max_age=int((LONGEST_LIFETIME if hosted else LOCAL_COOKIE_LIFETIME).total_seconds()),
        same_site="lax",
        https_only=hosted or settings.session_https_only,
    )
    if hosted:
        app.add_middleware(NeverStoredMiddleware)
    # Added after the others, so it runs before them: a request under another name reaches
    # nothing else.
    app.add_middleware(
        TrustedHostMiddleware, allowed_hosts=served_hosts(settings), www_redirect=False
    )
    if hosted:
        assert settings.oidc_issuer and settings.public_url  # `check_startup`
        app.add_middleware(
            SecurityHeadersMiddleware,
            headers=security_headers(settings.oidc_issuer, settings.public_url),
        )
    app.mount("/static", StaticFiles(directory=PROJECT_ROOT / "app" / "static"), name="static")
    app.include_router(accounts.router if hosted else developers.router)
    # Says itself who may open it: more than the other pages do (#262).
    app.include_router(your_account.router)
    for pages in (
        profile,
        domains,
        github_import,
        roadmaps,
        free_text_goals,
        follow_ups,
        gap_adjustments,
        progress,
        evidence,
        enrichment,
        market,
        product_needs,
        target_companies,
        skill_map,
    ):
        # Every other page needs a signed-in developer: no route can forget it.
        app.include_router(pages.router, dependencies=[Depends(require_developer)])
    install_api(app, picker=not hosted)
    app.include_router(website(website_build))
    your_account.answer_deleted_developers(app)
    if hosted:
        accounts.answer_refused_sign_outs(app)
    return app


try:
    app = create_app()
except UnsafeConfiguration as refused:
    sys.exit(str(refused))  # the message alone: a traceback would bury it
