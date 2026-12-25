"""Opt-in Sentry error reporting (#66, D24): off without a DSN, privacy-safe with one."""

import asyncio
import json
import socket
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
import sentry_sdk
from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage, BaseMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from langchain_core.prompts import ChatPromptTemplate
from pydantic import BaseModel, SecretStr

from app.config import PROJECT_ROOT, Settings
from app.domain.budget import Period, SiteWarning
from app.error_reporting import (
    FILTERED,
    init_error_reporting,
    report_site_warning,
    scrub_event,
)
from app.llm.factory import ChatModels
from app.main import create_app
from tests.acceptance.test_cap_agent import NOTICE, notice, open_free_text_goal
from tests.acceptance.test_cap_profile import create_developer
from tests.conftest import (
    CsrfTestClient,
    FakeChatModel,
    FakeSentryTransport,
    server_error,
    use_chat_models,
)

FAKE_DSN = "https://public@example.com/1"


def start_app(settings: Settings) -> CsrfTestClient:
    return CsrfTestClient(create_app(settings))


def test_with_a_dsn_the_app_starts_sentry_once_at_startup(settings: Settings) -> None:
    settings.sentry_dsn = SecretStr(FAKE_DSN)
    with start_app(settings):
        options = sentry_sdk.get_client().options
        assert sentry_sdk.is_initialized()
        assert options["environment"] == "development"
        assert options["data_collection"]["user_info"] is False
        assert options["traces_sample_rate"] == 0


def test_without_a_dsn_sentry_is_not_started(settings: Settings) -> None:
    assert settings.sentry_dsn is None
    with start_app(settings):
        assert not sentry_sdk.is_initialized()


SECRETS = (
    "my evidence text about Kubernetes",
    "dev@example.com",
    "sk-test-key",
    "session-cookie-value",
    "goal: become a Rust dev",
)


def test_an_unhandled_error_is_one_event_without_request_data(
    settings: Settings, sentry_transport: FakeSentryTransport
) -> None:
    settings.sentry_dsn = SecretStr(FAKE_DSN)
    app = create_app(settings)

    def boom(note: str) -> None:
        raise RuntimeError(f"failed for dev@example.com with sk-test-key: {note}")

    app.add_api_route("/boom", boom, methods=["POST"])
    with CsrfTestClient(app) as client, pytest.raises(RuntimeError):
        client.cookies.set("extra", SECRETS[3])
        client.post(
            "/boom?note=goal: become a Rust dev",
            json={"evidence": SECRETS[0], "email": SECRETS[1]},
            headers={"Authorization": "Bearer sk-test-key"},
        )
        sentry_sdk.flush()

    (event,) = sentry_transport.events
    assert event["exception"]["values"][0]["type"] == "RuntimeError"
    request = event.get("request", {})
    assert request.get("headers", {}) == {}
    assert not {"data", "cookies", "query_string"} & request.keys()
    dumped = json.dumps(event)
    assert [secret for secret in SECRETS if secret in dumped] == []
    local = (str(PROJECT_ROOT), str(Path.home()), socket.gethostname())
    assert [text for text in local if text in dumped] == []
    assert event["server_name"] == "waystack"


@pytest.mark.parametrize("outage", [True, False], ids=["outage switch", "provider error"])
def test_a_handled_ai_failure_sends_no_event(
    settings: Settings, sentry_transport: FakeSentryTransport, outage: bool
) -> None:
    settings.sentry_dsn = SecretStr(FAKE_DSN)
    settings.ai_outage = outage
    with CsrfTestClient(create_app(settings)) as client:
        use_chat_models(client, FakeChatModel(error=server_error()))
        create_developer(client)
        page = open_free_text_goal(client)
        sentry_sdk.flush()

    assert NOTICE in notice(page)
    assert sentry_transport.events == []


def test_scrub_event_keeps_the_error_and_drops_everything_typed_by_a_developer() -> None:
    event: dict[str, Any] = {
        "message": "goal: Rust",
        "logentry": {"message": "goal: Rust"},
        "user": {"email": "dev@example.com"},
        "extra": {"evidence": "text"},
        "request": {"method": "POST", "url": "http://x/y", "data": "a", "cookies": {"s": "1"}},
        "exception": {
            "values": [
                {
                    "type": "ValueError",
                    "value": "dev@example.com",
                    "stacktrace": {
                        "frames": [{"function": "f", "lineno": 3, "vars": {"k": "sk-test-key"}}]
                    },
                }
            ]
        },
        "breadcrumbs": {
            "values": [{"category": "app.llm", "message": "fell back", "data": {"a": 1}}]
        },
    }

    scrubbed = scrub_event(event, {})

    assert scrubbed["request"] == {"method": "POST", "url": "http://x/y"}
    assert scrubbed["exception"]["values"][0]["type"] == "ValueError"
    assert scrubbed["exception"]["values"][0]["stacktrace"]["frames"] == [
        {"function": "f", "lineno": 3}
    ]
    assert scrubbed["breadcrumbs"]["values"] == [{"category": "app.llm", "message": "fell back"}]
    assert "dev@example.com" not in json.dumps(scrubbed)
    assert not {"user", "extra", "logentry"} & scrubbed.keys()


def test_no_event_holds_a_local_path_or_a_line_of_source(
    settings: Settings, sentry_transport: FakeSentryTransport
) -> None:
    """The SDK adds the stack of the thread to an event without an exception."""
    settings.sentry_dsn = SecretStr(FAKE_DSN)
    init_error_reporting(settings)

    report_site_warning(SiteWarning(Period.DAY, date(2026, 12, 25), Decimal("0.80"), 50))
    sentry_sdk.capture_message("a line of SOURCE")  # a comment only the source has: MARKED
    try:
        raise ValueError("no")  # MARKED
    except ValueError:
        sentry_sdk.capture_exception()  # MARKED
    stack: dict[str, Any] = {
        "frames": [
            {
                "abs_path": f"{PROJECT_ROOT}/a.py",
                "filename": f"{PROJECT_ROOT}/a.py",
                "context_line": "MARKED",
            }
        ]
    }
    sentry_sdk.capture_event({"stacktrace": stack, "threads": {"values": [{"stacktrace": stack}]}})
    sentry_sdk.flush()

    assert len(sentry_transport.events) == 4
    for event in sentry_transport.events:
        whole = json.dumps(event)
        local = (str(PROJECT_ROOT), str(Path.home()), socket.gethostname(), "MARKED")
        assert [text for text in local if text in whole] == []
        assert "SiteWarning(Period" not in whole
    frames = sentry_transport.events[-1]["stacktrace"]["frames"]
    assert [frame["filename"] for frame in frames] == ["a.py"]


@pytest.mark.parametrize("typed", ["goal: Rust", "The site has used 50% of its AI budget, says I"])
def test_only_the_apps_own_fixed_messages_are_kept_whole(typed: str) -> None:
    own = SiteWarning(Period.DAY, date(2026, 12, 25), Decimal(1), 50).text

    assert scrub_event({"message": own}, {}) == {"message": own}
    assert scrub_event({"message": typed}, {}) == {"message": FILTERED}
    assert scrub_event({"message": f"{own} {typed}"}, {}) == {"message": FILTERED}
    assert scrub_event({}, {}) == {}


class Greeting(BaseModel):
    text: str


class ProviderModel(BaseChatModel):
    """A chat model on the real LangChain path (callbacks, tool binding, output parser):
    it raises `error`, or answers with a tool call when it has none."""

    error: Exception | None = None

    @property
    def _llm_type(self) -> str:
        return "provider"

    def bind_tools(self, tools: Any, **kwargs: Any) -> Any:  # pyright: ignore[reportIncompatibleMethodOverride]
        return self

    def _generate(self, messages: list[BaseMessage], *args: Any, **kwargs: Any) -> ChatResult:
        if self.error is not None:
            raise self.error
        call = {"name": "Greeting", "args": {"text": "hi"}, "id": "call-1"}
        return ChatResult(generations=[ChatGeneration(message=AIMessage("", tool_calls=[call]))])


PROMPT = ChatPromptTemplate.from_messages([("human", "Goal: {goal}")])
GOAL = "goal: become a Rust dev, my evidence: kubernetes notes"


async def ask_ai(model: ProviderModel) -> str:
    result = await ChatModels((model,)).ask(
        "greet",
        PROMPT,
        Greeting,
        {"goal": GOAL},
        validate=lambda greeting: greeting.text,
        fallback="fallback",
    )
    return result.value


def test_only_the_allowed_integrations_are_active(settings: Settings) -> None:
    settings.sentry_dsn = SecretStr(FAKE_DSN)
    with start_app(settings):
        active = set(sentry_sdk.get_client().integrations)

    assert {"fastapi", "starlette"} <= active
    assert not {"anthropic", "openai", "google_genai", "langchain", "langgraph"} & active
    assert not {"httpx", "httpx2", "aiohttp", "sqlalchemy"} & active


def test_a_provider_error_the_app_handles_sends_no_event(
    settings: Settings, sentry_transport: FakeSentryTransport
) -> None:
    settings.sentry_dsn = SecretStr(FAKE_DSN)
    with start_app(settings):
        answer = asyncio.run(ask_ai(ProviderModel(error=server_error())))
        sentry_sdk.flush()

    assert answer == "fallback"
    assert sentry_transport.events == []


def test_a_traced_request_sends_spans_without_prompts_paths_or_queries(
    settings: Settings, sentry_transport: FakeSentryTransport
) -> None:
    settings.sentry_dsn = SecretStr(FAKE_DSN)
    settings.sentry_traces_sample_rate = 1.0
    app = create_app(settings)

    async def greet() -> str:
        return await ask_ai(ProviderModel())

    app.add_api_route("/greet", greet)
    with CsrfTestClient(app) as client:
        assert client.get("/greet", params={"goal": GOAL}).json() == "hi"
        sentry_sdk.flush()

    assert sentry_transport.spans
    dumped = json.dumps(sentry_transport.spans)
    secrets = (GOAL, "Rust", "kubernetes", str(PROJECT_ROOT), "db.query.text")
    assert [text for text in secrets if text in dumped] == []
