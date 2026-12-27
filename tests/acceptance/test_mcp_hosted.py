"""The hosted MCP process (#302): who may call it, and that no tool reaches another developer's
data or the AI and search budget. Its requests go through the real ASGI app, with tokens and keys
made here.

**You added a tool?** Add it to `CALLS`, with the arguments of a valid call; `Roadmap` and `Step`
stand for the ID of the caller's own.
"""

import asyncio
import json
import logging
import time
from collections.abc import Callable, Generator, Iterator, Mapping
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from typing import Any, NamedTuple
from unittest.mock import patch

import httpx
import httpx2
import pytest
from langchain_core.language_models import BaseChatModel
from langchain_tavily import TavilyExtract, TavilySearch
from mcp import Client
from mcp.client.streamable_http import streamable_http_client
from pydantic import SecretStr
from sqlalchemy import Engine
from sqlmodel import Session, SQLModel, col, select, update
from starlette.applications import Starlette
from starlette.testclient import TestClient

from app.account_deletion import delete_developer
from app.domain.budget import Budget
from app.domain.path import StepStatus
from app.domain.profile import Level
from app.kept_usage import Fingerprints
from app.llm.factory import ChatModels
from app.mcp.hosted import MAX_BODY_BYTES, create_hosted_app
from app.mcp.tools import READ, WRITE, WRITE_TOOLS
from app.models import Account, EmailRefusal, LedgerEntry, PathVersion, Roadmap, Step
from tests.conftest import database_at_head
from tests.databases import TestRun
from tests.hosted import ISSUER, FakeSignInService, hosted_app, hosted_browser, hosted_settings
from tests.two_developers import (
    MODELS,
    Answers,
    Rows,
    SignedIn,
    dump,
    engine_of,
    restore,
    rows_of,
    sign_up,
)
from tests.unit.test_tokens import new_key, sign

MCP_SITE = "https://api.waystack.example.com"
MCP_URL = f"{MCP_SITE}/mcp"
METADATA = f"{MCP_SITE}/.well-known/oauth-protected-resource/mcp"
UNKNOWN_ID = 999_999

CALLS: dict[str, dict[str, type[SQLModel]]] = {
    "list_roadmaps": {},
    "get_skill_profile": {},
    "get_gap": {"roadmap_id": Roadmap},
    "get_learning_path": {"roadmap_id": Roadmap},
    "get_next_step": {"roadmap_id": Roadmap},
    "complete_step": {"roadmap_id": Roadmap, "step_id": Step},
}
TAKES_AN_ID = [tool for tool, arguments in CALLS.items() if arguments]


class World(NamedTuple):
    first: SignedIn
    second: SignedIn
    service: FakeSignInService
    assistant: TestClient
    app: Starlette
    engine: Engine
    before: Rows

    def token(self, who: SignedIn | str, **claims: Any) -> str:
        if isinstance(who, str):
            says = {
                "sub": who,
                "client_id": "https://assistant.example.com",
                "waystack_grant": "1",
                "waystack_grant_type": "authorization_code",
            }
        else:
            says = {"sub": who.marker, **who.assistant}
        return sign(self.service.signing_key, **{"aud": MCP_URL, **says, **claims})

    def post(
        self, token: str | None, tool: str = "list_roadmaps", **arguments: Any
    ) -> httpx2.Response:
        """Call a tool as an assistant does."""
        call = {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {"name": tool, "arguments": arguments},
        }
        return self.send(token, call)

    def send(self, token: str | None, body: Any, **headers: str) -> httpx2.Response:
        if token is not None:
            headers["Authorization"] = f"Bearer {token}"
        headers["Accept"] = "application/json, text/event-stream"
        return self.assistant.post("/mcp", json=body, headers=headers)

    def call(self, who: SignedIn, tool: str, **arguments: Any) -> dict[str, Any]:
        """The result of a call that is let through: a success, or the tool's own error."""
        answer = self.post(self.token(who), tool, **arguments)
        assert answer.status_code == 200, answer.text
        return answer.json()["result"]

    def own_ids(self, who: SignedIn, tool: str) -> dict[str, int]:
        return {name: who.usable_id(table, who.role_roadmap) for name, table in CALLS[tool].items()}


@pytest.fixture(scope="module")
def shared_world(
    tmp_path_factory: pytest.TempPathFactory,
    postgres_run: TestRun | None,
    migrated_template: str | None,
) -> Iterator[World]:
    """Two developers of the hosted site with data in every table, and the MCP process on the same
    database. Its environment holds every key, which it must not use."""
    service = FakeSignInService()
    folder = tmp_path_factory.mktemp("mcp")
    with (
        database_at_head(folder, postgres_run, migrated_template) as url,
        pytest.MonkeyPatch.context() as patched,
    ):
        patched.setattr("app.config.DECIDED", Budget())  # as in test_isolation.py
        site = hosted_app(url, service)
        with hosted_browser(site) as browser:
            other = hosted_browser(site)
            other.portal = browser.portal
            second = sign_up(
                browser,
                "BoOnly",
                Answers(Level.INTERMEDIATE, 4, "7 months", MODELS[0], "Common LANG"),
                service,
            )
            first = sign_up(
                other,
                "AdaOnly",
                Answers(Level.ADVANCED, 6, "9 months", MODELS[1], "cOmMoN lAnG"),
                service,
            )
            engine = engine_of(browser)
            with no_provider():
                app = mcp_app(
                    url,
                    service.answer_the_app,
                    anthropic_api_key=SecretStr("test-key"),
                    openai_api_key=SecretStr("test-key"),
                    tavily_api_key=SecretStr("test-key"),
                )
                with TestClient(app, base_url=MCP_SITE) as assistant:
                    yield World(first, second, service, assistant, app, engine, dump(engine))


def mcp_app(
    database_url: str, answer: Callable[[httpx.Request], httpx.Response], **settings: Any
) -> Starlette:
    """The MCP process on `database_url`, whose requests to the sign-in service get `answer`."""
    # A test database is SQLite, or public: tests/unit/test_hosting.py has the check.
    with patch("app.mcp.hosted.check_mcp_startup"):
        return create_hosted_app(
            hosted_settings(database_url, mcp_public_url=MCP_URL, **settings),
            issuer_transport=httpx.MockTransport(answer),
        )


@contextmanager
def no_provider() -> Generator[None]:
    """Whatever would build a chat model or a search fails."""

    def refuse(*_: Any, **__: Any) -> None:
        raise AssertionError("the MCP process configured an AI or search provider")

    with pytest.MonkeyPatch.context() as patched:
        for provider in (ChatModels, BaseChatModel, TavilySearch, TavilyExtract):
            patched.setattr(provider, "__init__", refuse)
        yield


@pytest.fixture
def world(shared_world: World) -> Iterator[World]:
    yield shared_world
    shared_world.service.up = True
    if dump(shared_world.engine) != shared_world.before:
        restore(shared_world.engine, shared_world.before)


# --- Who may call it -------------------------------------------------------------------------


def challenge(answer: httpx2.Response) -> str:
    return answer.headers["WWW-Authenticate"]


def test_without_a_token_the_answer_says_where_to_sign_in(world: World) -> None:
    answer = world.post(None)

    assert answer.status_code == 401
    assert f'resource_metadata="{METADATA}"' in challenge(answer)
    assert f'scope="{READ} {WRITE}"' in challenge(answer)
    metadata = world.assistant.get(METADATA).json()
    assert metadata["resource"] == MCP_URL
    assert metadata["authorization_servers"] == [ISSUER]
    assert metadata["scopes_supported"] == [READ, WRITE]


@pytest.mark.parametrize(
    "claims",
    [
        {"exp": int(time.time()) - 60},
        {"aud": "https://waystack.example.com"},
        {"aud": [MCP_URL, "https://other.example.com"]},
        {"iss": "https://other.example.com/oidc"},
        {"typ": "JWT"},
    ],
    ids=["expired", "another audience", "two audiences", "another issuer", "ID token"],
)
def test_a_token_that_is_not_for_this_server_is_refused(
    world: World, claims: dict[str, Any]
) -> None:
    answer = world.post(world.token(world.second, **claims))

    assert answer.status_code == 401
    assert 'error="invalid_token"' in challenge(answer)
    assert "BoOnly" not in answer.text


def test_a_token_signed_by_someone_else_is_refused(world: World) -> None:
    assert world.post(sign(new_key(), aud=MCP_URL, sub="BoOnly")).status_code == 401


def test_a_token_without_the_read_permission_is_refused(world: World) -> None:
    for scope in ("openid", WRITE, None):
        answer = world.post(world.token(world.second, scope=scope))

        assert answer.status_code == 403
        assert 'error="insufficient_scope"' in challenge(answer)


def test_completing_a_step_needs_the_write_permission(world: World) -> None:
    ids = world.own_ids(world.second, "complete_step")
    reader = world.token(world.second, scope=READ)

    answer = world.post(reader, "complete_step", **ids)

    assert answer.status_code == 403
    assert 'error="insufficient_scope"' in challenge(answer)
    assert f'scope="{READ} {WRITE}"' in challenge(answer)  # what to ask the person for
    assert f'resource_metadata="{METADATA}"' in challenge(answer)
    assert dump(world.engine) == world.before
    assert world.post(reader, "get_next_step").json()["result"]["isError"] is False


def test_the_tool_itself_checks_the_write_permission_too(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("app.mcp.hosted.WRITE_TOOLS", frozenset[str]())
    ids = world.own_ids(world.second, "complete_step")

    answer = world.post(world.token(world.second, scope=READ), "complete_step", **ids)

    assert answer.json()["result"]["isError"] is True
    assert WRITE in answer.text
    assert dump(world.engine) == world.before


def test_a_token_is_not_refused_while_the_signing_keys_are_unknown(world: World) -> None:
    """A 401 would make people sign in again, which cannot help."""
    down = FakeSignInService(up=False)
    with TestClient(mcp_app("sqlite://", down.answer), base_url=MCP_SITE) as assistant:
        answer = assistant.post(
            "/mcp", json={}, headers={"Authorization": f"Bearer {world.token(world.second)}"}
        )

    assert answer.status_code == 503
    assert "WWW-Authenticate" not in answer.headers
    assert int(answer.headers["Retry-After"]) > 0


def test_only_the_public_name_and_origin_are_answered(world: World) -> None:
    token = world.token(world.second)

    assert world.send(token, {}, Host="evil.example.com").status_code == 400
    assert world.send(token, {}, Host="localhost").status_code == 400
    assert world.send(token, {}, Origin="https://evil.example.com").status_code == 403
    assert world.assistant.get(METADATA, headers={"Host": "evil.example.com"}).status_code == 400


def test_a_huge_body_is_refused(world: World) -> None:
    body = {"padding": "x" * MAX_BODY_BYTES}

    assert world.send(world.token(world.second), body).status_code == 413


@pytest.mark.parametrize("body", [[], "text", {"method": "tools/call", "params": []}, None])
def test_an_odd_body_is_a_client_error(world: World, body: Any) -> None:
    assert 400 <= world.send(world.token(world.second), body).status_code < 500


# --- Accounts that get nothing ---------------------------------------------------------------


def refused_everywhere(world: World, token: str) -> None:
    before = dump(world.engine)
    for tool in CALLS:
        ids = world.own_ids(world.first, tool)
        result = world.post(token, tool, **ids).json()["result"]
        assert result["isError"] is True
        assert "Sign in on the Waystack website" in json.dumps(result)
        assert "structuredContent" not in result
    assert dump(world.engine) == before


def test_someone_without_an_account_gets_nothing(world: World) -> None:
    refused_everywhere(world, world.token("stranger"))


def test_an_account_whose_email_is_refused_gets_nothing(world: World) -> None:
    with Session(world.engine) as session:
        session.exec(
            update(Account)
            .where(col(Account.developer_id) == world.second.id)
            .values(email_refusal=EmailRefusal.TEMPORARY)
        )
        session.commit()

    refused_everywhere(world, world.token(world.second))


def test_a_deleted_account_gets_nothing_though_its_token_is_valid(world: World) -> None:
    token = world.token(world.second)
    assert world.post(token).json()["result"]["isError"] is False
    with Session(world.engine) as session:
        fingerprints = Fingerprints.from_secret("test-key")
        delete_developer(session, world.second.id, fingerprints, now=datetime.now(UTC))

    refused_everywhere(world, token)


# --- Each developer's own data only, and no spending -----------------------------------------


def test_the_table_has_every_tool(world: World) -> None:
    listed = world.send(
        world.token(world.second), {"jsonrpc": "2.0", "id": 1, "method": "tools/list"}
    ).json()["result"]["tools"]

    assert {tool["name"] for tool in listed} == set(CALLS)
    writing = {tool["name"] for tool in listed if not tool["annotations"]["readOnlyHint"]}
    assert writing == WRITE_TOOLS
    (completes,) = (tool for tool in listed if tool["name"] == "complete_step")
    assert "self-reported" in completes["description"]


def owned_ids(rows: Rows, who: SignedIn, table: str) -> set[int]:
    return {row["id"] for row in rows_of(who, rows)[table]}


@pytest.mark.parametrize("tool", CALLS)
def test_a_tool_shows_and_changes_only_the_callers_data(world: World, tool: str) -> None:
    result = world.call(world.second, tool, **world.own_ids(world.second, tool))

    assert result["isError"] is False, result
    text = json.dumps(result, ensure_ascii=False)
    assert world.first.marker.casefold() not in text.casefold()
    assert world.first.spelling not in text
    after = dump(world.engine)
    assert rows_of(world.first, after) == rows_of(world.first, world.before)


@pytest.mark.parametrize("tool", TAKES_AN_ID)
def test_anothers_id_answers_as_one_that_does_not_exist(world: World, tool: str) -> None:
    own, theirs = world.own_ids(world.second, tool), world.own_ids(world.first, tool)
    for name in own:
        unknown = world.call(world.second, tool, **{**own, name: UNKNOWN_ID})
        result = world.call(world.second, tool, **{**own, name: theirs[name]})

        assert result["isError"] is True
        assert result == unknown
    unknown = world.call(world.second, tool, **dict.fromkeys(own, UNKNOWN_ID))
    assert world.call(world.second, tool, **theirs) == unknown
    assert dump(world.engine) == world.before


@pytest.mark.parametrize("tool", CALLS)
def test_no_tool_spends_any_of_the_budget(world: World, tool: str) -> None:
    """The world's fixture also makes building any provider fail, with every key set."""
    world.call(world.second, tool, **world.own_ids(world.second, tool))

    ledger = str(LedgerEntry.__tablename__)
    assert world.before[ledger]  # there was something to change
    assert dump(world.engine)[ledger] == world.before[ledger]


def test_a_completed_step_is_self_reported(world: World) -> None:
    ids = world.own_ids(world.second, "complete_step")
    with Session(world.engine) as session:
        skill = session.get_one(Step, ids["step_id"]).skill

    path = world.call(world.second, "complete_step", **ids)["structuredContent"]

    with Session(world.engine) as session:
        latest = session.exec(
            select(PathVersion)
            .where(PathVersion.roadmap_id == ids["roadmap_id"])
            .order_by(col(PathVersion.number).desc())
        ).first()
        assert latest is not None and latest.number == path["version"]
        (step,) = (step for step in latest.steps if step.skill == skill)
        assert step.status is StepStatus.DONE_SELF_REPORTED
        new_id = step.id

    done = dump(world.engine)
    assert new_id != ids["step_id"]
    for step_id in (ids["step_id"], new_id):
        again = world.call(world.second, "complete_step", **{**ids, "step_id": step_id})
        assert again["isError"] is True
        assert "done already. Nothing changed" in json.dumps(again)
    assert dump(world.engine) == done


# --- Its use, its errors and its logs --------------------------------------------------------


def test_use_through_an_assistant_counts_as_activity(world: World) -> None:
    long_ago = datetime.now(UTC) - timedelta(days=60)
    with Session(world.engine) as session:
        session.exec(update(Account).values(last_active_at=long_ago))
        session.commit()

    world.call(world.second, "list_roadmaps")

    with Session(world.engine) as session:
        active: Mapping[int, datetime] = {
            account.developer_id: account.last_active_at
            for account in session.exec(select(Account))
        }
    assert datetime.now(UTC) - active[world.second.id].replace(tzinfo=UTC) < timedelta(minutes=5)
    assert active[world.first.id].replace(tzinfo=UTC) == long_ago


def test_a_crash_tells_the_assistant_nothing(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    def crash(*_: Any) -> None:
        raise RuntimeError("internal detail")

    monkeypatch.setattr("app.mcp.tools.profile_out", crash)

    result = world.call(world.second, "get_skill_profile")

    assert result["isError"] is True
    assert result["content"][0]["text"] == "Error executing tool get_skill_profile"


def test_logs_hold_no_token_and_nobodys_name(
    world: World, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    good, expired = world.token(world.second), world.token(world.second, exp=1)

    for tool in CALLS:
        world.post(good, tool, **world.own_ids(world.second, tool))
    world.post(good, "get_gap", roadmap_id=UNKNOWN_ID)
    world.post(expired)
    world.post(world.token("stranger-subject"))

    assert caplog.text
    for secret in (good, expired, "BoOnly", "stranger-subject"):
        assert secret not in caplog.text


def test_a_real_client_connects_over_http(world: World) -> None:
    """Both protocol versions the SDK speaks, through its own client."""

    async def use(mode: Any) -> tuple[set[str], Any]:
        # A manager runs once, so this app is not the fixture's.
        database_url = world.engine.url.render_as_string(hide_password=False)
        app = mcp_app(database_url, world.service.answer_the_app)
        async with (
            app.router.lifespan_context(app),
            httpx2.AsyncClient(
                transport=httpx2.ASGITransport(app=app),
                headers={"Authorization": f"Bearer {world.token(world.second)}"},
            ) as http,
            Client(streamable_http_client(MCP_URL, http_client=http), mode=mode) as client,
        ):
            tools = await client.list_tools()
            profile = await client.call_tool("get_skill_profile", {})
            return {tool.name for tool in tools.tools}, profile.structured_content

    for mode in ("auto", "legacy"):
        names, profile = asyncio.run(use(mode))
        assert names == set(CALLS)
        assert profile["display_name"] == "BoOnly Example"
