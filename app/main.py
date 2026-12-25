"""Application entry point: `uv run fastapi dev app/main.py`."""

import logging
import secrets
import sys
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager

import httpx
from fastapi import Depends, FastAPI
from fastapi.staticfiles import StaticFiles
from starlette.middleware.sessions import SessionMiddleware
from starlette.middleware.trustedhost import TrustedHostMiddleware

from app.api import (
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
)
from app.api.v1 import install_api
from app.config import PROJECT_ROOT, AppMode, Settings
from app.csrf import verify_csrf
from app.db import create_db_engine, earlier_file_notice
from app.domain.goal_templates import load_goal_templates
from app.domain.skill_graph import load_skill_graph
from app.error_reporting import init_error_reporting
from app.github import PublicGitHubClient
from app.hosting import UnsafeConfiguration, check_startup, served_hosts
from app.ledger import Ledger, LedgerMeter
from app.llm.factory import build_chat_models
from app.llm.switches import SwitchScopeMiddleware
from app.llm.tavily import build_link_reader, build_market_search, build_resource_search
from app.logs import show_app_logs

logger = logging.getLogger(__name__)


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


def create_app(settings: Settings | None = None) -> FastAPI:
    show_app_logs()
    settings = settings or Settings()
    check_startup(settings)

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
        meter = LedgerMeter(Ledger(app.state.engine, settings.budget))
        app.state.chat_models = build_chat_models(settings, meter=meter)
        app.state.limits = settings.limits
        app.state.llm_deadline_seconds = settings.llm_deadline_seconds
        app.state.link_reader = build_link_reader(settings, meter)
        app.state.resource_search = build_resource_search(settings, meter)
        app.state.market_search = build_market_search(settings, meter)
        app.state.market_min_score = settings.market_min_score
        app.state.tavily_timeout_seconds = settings.tavily_timeout_seconds
        try:
            async with httpx.AsyncClient(timeout=settings.github_timeout_seconds) as http:
                app.state.github_client = _github_client(settings, http)
                yield
        finally:
            app.state.engine.dispose()

    app = FastAPI(
        title="Waystack",
        lifespan=lifespan,
        dependencies=[Depends(verify_csrf)],
        # Without a schema there is no /docs or /redoc either: they are not public.
        openapi_url=None if settings.app_mode is AppMode.HOSTED else "/openapi.json",
    )
    app.add_middleware(SwitchScopeMiddleware)
    app.add_middleware(
        SessionMiddleware,
        secret_key=_session_key(settings),
        same_site="lax",
        https_only=settings.session_https_only,
    )
    # Added last, so it runs first: a request under another name reaches nothing else.
    app.add_middleware(
        TrustedHostMiddleware, allowed_hosts=served_hosts(settings), www_redirect=False
    )
    app.mount("/static", StaticFiles(directory=PROJECT_ROOT / "app" / "static"), name="static")
    app.include_router(developers.router)
    app.include_router(profile.router)
    app.include_router(domains.router)
    app.include_router(github_import.router)
    app.include_router(roadmaps.router)
    app.include_router(free_text_goals.router)
    app.include_router(follow_ups.router)
    app.include_router(gap_adjustments.router)
    app.include_router(progress.router)
    app.include_router(evidence.router)
    app.include_router(enrichment.router)
    app.include_router(market.router)
    app.include_router(product_needs.router)
    app.include_router(target_companies.router)
    app.include_router(skill_map.router)
    install_api(app)
    return app


try:
    app = create_app()
except UnsafeConfiguration as refused:
    sys.exit(str(refused))  # the message alone: a traceback would bury it
