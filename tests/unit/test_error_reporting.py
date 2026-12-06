"""Opt-in Sentry error reporting (#66, D24): off without a DSN, privacy-safe with one."""

import json
from typing import Any

import pytest
import sentry_sdk
from pydantic import SecretStr

from app.config import Settings
from app.error_reporting import scrub_event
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
