"""LLM provider factory: chat models built from settings, without any network call."""

import asyncio
from typing import Any

import pytest
from langchain_anthropic import ChatAnthropic
from langchain_core.language_models import BaseChatModel
from langchain_core.language_models.fake_chat_models import FakeListChatModel
from langchain_google_genai import ChatGoogleGenerativeAI
from langchain_ollama import ChatOllama
from langchain_openai import ChatOpenAI
from langsmith import traceable, tracing_context  # pyright: ignore[reportUnknownVariableType]
from langsmith.utils import tracing_is_enabled
from pydantic import SecretStr, ValidationError

from app.config import Settings
from app.llm.factory import ChatModels, build_chat_models
from app.llm.paid_calls import LogMeter
from evals.goal_interpretation import ExpectedOutputs


class RecordingInit:
    """Stands in for `init_chat_model`: records each call and returns a dummy model."""

    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []

    def __call__(self, model: str, **kwargs: Any) -> BaseChatModel:
        self.calls.append({"model": model, **kwargs})
        return FakeListChatModel(responses=[model])


def settings(**values: Any) -> Settings:
    return Settings(_env_file=None, **values)  # pyright: ignore[reportCallIssue]


def test_the_default_is_a_haiku_class_claude_model_with_a_4s_timeout_and_2_retries() -> None:
    """The retries are the app's: the client makes one attempt, so that each is metered."""
    chat_models = build_chat_models(
        settings(anthropic_api_key=SecretStr("test-key")), meter=LogMeter()
    )

    [model] = chat_models.models
    assert isinstance(model, ChatAnthropic)
    assert model.model == "claude-haiku-5-5"  # the current Haiku-class model
    assert model.default_request_timeout == 4
    assert model.max_retries == 0
    assert chat_models.max_retries == 2


def test_the_provider_model_timeout_and_retries_come_from_settings() -> None:
    init = RecordingInit()

    chat_models = build_chat_models(
        settings(
            llm_provider="openai",
            llm_model="gpt-test",
            llm_timeout_seconds=7,
            llm_max_retries=1,
            openai_api_key=SecretStr("test-key"),
        ),
        meter=LogMeter(),
        init=init,
    )

    [call] = init.calls
    assert call["model"] == "gpt-test"
    assert call["model_provider"] == "openai"
    assert call["timeout"] == 7
    assert call["max_retries"] == 0
    assert chat_models.max_retries == 1
    assert call["api_key"].get_secret_value() == "test-key"


def test_the_fallback_chain_is_built_in_the_order_of_the_settings() -> None:
    init = RecordingInit()

    chat_models = build_chat_models(
        settings(
            anthropic_api_key=SecretStr("test-key"),
            openrouter_api_key=SecretStr("test-key"),
            llm_fallbacks="ollama:llama3.1, openrouter:some/model",
        ),
        meter=LogMeter(),
        init=init,
    )

    assert [(c["model_provider"], c["model"]) for c in init.calls] == [
        ("anthropic", "claude-haiku-5-5"),
        ("ollama", "llama3.1"),
        ("openai", "some/model"),  # OpenRouter speaks the OpenAI API at its own base URL
    ]
    assert len(chat_models.models) == 3
    assert all(
        c["timeout"] == 4 and c["max_retries"] == 0
        for c in init.calls
        if c["model_provider"] != "ollama"
    )
    assert init.calls[1]["base_url"] == "http://localhost:11434"
    assert init.calls[2]["base_url"] == "https://openrouter.ai/api/v1"


def test_a_provider_without_its_key_is_left_out_of_the_chain() -> None:
    init = RecordingInit()

    chat_models = build_chat_models(
        settings(llm_fallbacks="openai:gpt-test,ollama:llama3.1"), meter=LogMeter(), init=init
    )

    assert [c["model_provider"] for c in init.calls] == ["ollama"]
    assert len(chat_models.models) == 1


@pytest.mark.parametrize(
    "values",
    [
        {"llm_provider": "skynet"},
        {"llm_fallbacks": "skynet:t-800"},
        {"llm_fallbacks": "anthropic"},
        {"llm_max_retries": 3},
        {"llm_timeout_seconds": 0},
    ],
)
def test_an_unknown_provider_or_unbounded_setting_is_rejected_at_startup(
    values: dict[str, Any],
) -> None:
    with pytest.raises(ValidationError):
        settings(**values)


def test_the_outage_switch_is_off_by_default_and_read_from_the_environment(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert settings().ai_outage is False

    monkeypatch.setenv("AI_OUTAGE", "true")

    assert settings().ai_outage is True


def test_provider_keys_are_secret_settings_never_shown(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-anthropic-key")

    loaded = settings()

    assert loaded.anthropic_api_key is not None
    assert "test-anthropic-key" not in repr(loaded)
    assert "test-anthropic-key" not in loaded.model_dump_json()


def test_langsmith_tracing_is_off_unless_configured() -> None:
    assert (
        build_chat_models(
            settings(anthropic_api_key=SecretStr("test-key")), meter=LogMeter()
        ).tracing
        is None
    )

    traced = build_chat_models(
        settings(
            anthropic_api_key=SecretStr("test-key"),
            langsmith_tracing=True,
            langsmith_api_key=SecretStr("test-key"),
        ),
        meter=LogMeter(),
    )

    assert traced.tracing is not None
    assert traced.callbacks == ()  # the one mechanism is the tracing scope


def test_the_trace_project_comes_from_langsmith_project(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("LANGSMITH_PROJECT", "demo-project")
    configured = Settings(
        _env_file=None,  # pyright: ignore[reportCallIssue]
        anthropic_api_key=SecretStr("test-key"),
        langsmith_tracing=True,
        langsmith_api_key=SecretStr("test-key"),
    )

    tracing = build_chat_models(configured, meter=LogMeter()).tracing

    assert tracing is not None
    assert tracing.project == "demo-project"


def test_langsmith_tracing_without_a_key_stays_off() -> None:
    chat_models = build_chat_models(
        settings(anthropic_api_key=SecretStr("test-key"), langsmith_tracing=True), meter=LogMeter()
    )

    assert chat_models.tracing is None


def test_a_provider_whose_integration_is_not_installed_is_left_out_with_a_warning(
    caplog: pytest.LogCaptureFixture,
) -> None:
    def init(model: str, **kwargs: Any) -> BaseChatModel:
        if kwargs["model_provider"] == "ollama":
            raise ImportError("No module named 'langchain_ollama'")
        return FakeListChatModel(responses=[model])

    chat_models = build_chat_models(
        settings(anthropic_api_key=SecretStr("test-key"), llm_fallbacks="ollama:llama3.1"),
        meter=LogMeter(),
        init=init,
    )

    assert len(chat_models.models) == 1
    assert "ollama" in caplog.text
    assert "uv add" not in caplog.text


def test_any_error_building_a_provider_leaves_it_out_with_a_warning_naming_only_its_class(
    caplog: pytest.LogCaptureFixture,
) -> None:
    class SecretProblem(Exception):
        pass

    def init(model: str, **kwargs: Any) -> BaseChatModel:
        if kwargs["model_provider"] == "ollama":
            raise SecretProblem("api key sk-leaked-value is bad")
        return FakeListChatModel(responses=[model])

    chat_models = build_chat_models(
        settings(anthropic_api_key=SecretStr("test-key"), llm_fallbacks="ollama:llama3.1"),
        meter=LogMeter(),
        init=init,
    )

    assert len(chat_models.models) == 1
    assert "ollama" in caplog.text
    assert "SecretProblem" in caplog.text
    assert "sk-leaked-value" not in caplog.text
    assert "test-key" not in caplog.text


def test_ollama_gets_its_timeout_through_the_http_client_and_no_unsupported_retries() -> None:
    init = RecordingInit()

    build_chat_models(
        settings(llm_provider="ollama", llm_model="llama3.1"), meter=LogMeter(), init=init
    )

    [call] = init.calls
    assert call["client_kwargs"] == {"timeout": 4}
    assert "timeout" not in call  # ChatOllama has no such field
    assert "max_retries" not in call  # ChatOllama does not retry


def real_chain() -> dict[str, BaseChatModel]:
    """The five providers' real chat classes, built by the factory with fake keys."""
    key = SecretStr("test-key")
    chat_models = build_chat_models(
        settings(
            llm_provider="ollama",
            llm_model="llama3.1",
            llm_timeout_seconds=3,
            llm_max_retries=1,
            llm_fallbacks="openai:gpt-test,openrouter:vendor/model,google_genai:gemini-test",
            openai_api_key=key,
            openrouter_api_key=key,
            google_api_key=key,
            anthropic_api_key=key,
        ),
        meter=LogMeter(),
    )
    return {type(model).__name__ + str(i): model for i, model in enumerate(chat_models.models)}


def test_every_provider_builds_its_real_chat_class_without_extra_installs() -> None:
    names = [type(model).__name__ for model in real_chain().values()]

    assert names == ["ChatOllama", "ChatOpenAI", "ChatOpenAI", "ChatGoogleGenerativeAI"]


def test_the_real_ollama_client_receives_the_timeout() -> None:
    [real] = [m for m in real_chain().values() if isinstance(m, ChatOllama)]

    assert real.client_kwargs == {"timeout": 3.0}
    assert real._client._client.timeout.read == 3.0  # pyright: ignore[reportPrivateUsage]
    assert real._async_client._client.timeout.read == 3.0  # pyright: ignore[reportPrivateUsage]


def test_the_real_openai_and_openrouter_models_get_timeout_and_base_url_without_retries() -> None:
    openai_model, openrouter = [m for m in real_chain().values() if isinstance(m, ChatOpenAI)]

    for model in (openai_model, openrouter):
        assert model.request_timeout == 3
        assert model.max_retries == 0
    assert str(openrouter.openai_api_base) == "https://openrouter.ai/api/v1"
    assert openai_model.openai_api_base is None


def test_the_real_gemini_model_gets_its_timeout_and_a_single_attempt() -> None:
    [gemini] = [m for m in real_chain().values() if isinstance(m, ChatGoogleGenerativeAI)]

    assert gemini.timeout == 3
    assert gemini.max_retries == 1  # attempts in all: the app retries, not the client


def test_gemini_with_no_retries_makes_one_attempt_not_the_sdk_default() -> None:
    chat_models = build_chat_models(
        settings(
            llm_provider="google_genai",
            llm_model="gemini-test",
            llm_max_retries=0,
            google_api_key=SecretStr("test-key"),
        ),
        meter=LogMeter(),
    )

    [gemini] = chat_models.models
    assert isinstance(gemini, ChatGoogleGenerativeAI)
    assert gemini.max_retries == 1  # 0 would mean the SDK's own default of several retries


def test_the_tracing_scope_disables_env_driven_tracing_outside_a_traced_run() -> None:
    async def inside() -> bool | str:
        async with ChatModels(()).tracing_scope():
            return tracing_is_enabled()

    with tracing_context(enabled="local"):  # what an exported LANGSMITH_TRACING amounts to
        assert asyncio.run(inside()) is False


def test_the_tracing_scope_leaves_tracing_to_a_run_already_being_traced() -> None:
    """An experiment's target runs inside a traced run: the graph's runs nest under it."""

    @traceable
    async def experiment_target() -> bool | str:
        async with ChatModels(()).tracing_scope():
            return tracing_is_enabled()

    with tracing_context(enabled="local"):
        assert asyncio.run(experiment_target()) == "local"


def test_an_expected_goal_without_skills_is_refused() -> None:
    with pytest.raises(ValidationError):
        ExpectedOutputs(template="python-backend", skill_ids=())


def test_a_shell_exported_switch_and_key_turn_the_app_setting_on(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The setting is read from the process environment as well as the env file, and the
    process environment wins: unsetting it in the env file does not turn tracing off."""
    monkeypatch.setenv("LANGSMITH_TRACING", "true")
    monkeypatch.setenv("LANGSMITH_API_KEY", "test-key")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")

    chat_models = build_chat_models(Settings(_env_file=None), meter=LogMeter())  # pyright: ignore[reportCallIssue]

    assert chat_models.tracing is not None


@pytest.mark.parametrize(
    "exported",
    [
        {"LANGCHAIN_TRACING_V2": "true"},
        {"LANGCHAIN_TRACING_V2": "true", "LANGCHAIN_API_KEY": "test-key"},
        {"LANGSMITH_TRACING": "true"},  # the switch without a key
        {"LANGSMITH_API_KEY": "test-key"},  # a key without the switch
    ],
)
def test_other_shell_variables_leave_the_app_setting_off(
    monkeypatch: pytest.MonkeyPatch, exported: dict[str, str]
) -> None:
    for variable, value in exported.items():
        monkeypatch.setenv(variable, value)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")

    chat_models = build_chat_models(Settings(_env_file=None), meter=LogMeter())  # pyright: ignore[reportCallIssue]

    assert chat_models.tracing is None
