from datetime import timedelta
from pathlib import Path

import pytest
from pydantic import ValidationError

from app.config import Settings
from tests.conftest import isolated_settings

ENV_EXAMPLE = Path(__file__).parents[2] / ".env.example"


def test_the_session_secret_is_read_from_the_environment_and_never_shown(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("SESSION_SECRET", "test-key")

    settings = Settings(_env_file=None)  # pyright: ignore[reportCallIssue]

    assert settings.session_secret is not None
    assert settings.session_secret.get_secret_value() == "test-key"
    assert "test-key" not in repr(settings)
    assert "test-key" not in settings.model_dump_json()


def test_an_empty_session_secret_counts_as_unset(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SESSION_SECRET", "")

    assert Settings(_env_file=None).session_secret is None  # pyright: ignore[reportCallIssue]


def test_github_needs_no_token_and_an_optional_one_is_never_shown(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("GITHUB_TOKEN", raising=False)
    assert Settings(_env_file=None).github_token is None  # pyright: ignore[reportCallIssue]

    monkeypatch.setenv("GITHUB_TOKEN", "test-token")
    settings = Settings(_env_file=None)  # pyright: ignore[reportCallIssue]

    assert settings.github_token is not None
    assert "test-token" not in repr(settings)
    assert "test-token" not in settings.model_dump_json()


@pytest.mark.parametrize(
    "name",
    [
        "SESSION_SECRET",
        "DATABASE_URL",
        "SKILL_GRAPH_PATH",
        "GITHUB_TOKEN",
        "GITHUB_API_URL",
        "GITHUB_RAW_URL",
        "GITHUB_TIMEOUT_SECONDS",
        "LLM_PROVIDER",
        "LLM_MODEL",
        "LLM_FALLBACKS",
        "LLM_TIMEOUT_SECONDS",
        "LLM_MAX_RETRIES",
        "AI_OUTAGE",
        "ANTHROPIC_API_KEY",
        "OPENAI_API_KEY",
        "GOOGLE_API_KEY",
        "OPENROUTER_API_KEY",
        "OLLAMA_BASE_URL",
        "TAVILY_API_URL",
        "LANGSMITH_TRACING",
        "LANGSMITH_API_KEY",
        "LANGSMITH_PROJECT",
        "SESSION_HTTPS_ONLY",
        "MAX_PATH_STEPS",
        "MAX_ENRICHMENT_ATTEMPTS",
        "SITE_BUDGET_YEAR_USD",
        "SITE_BUDGET_MONTH_USD",
        "SITE_BUDGET_DAY_USD",
        "AI_ALLOWANCE_MONTH_USD",
        "AI_ALLOWANCE_DAY_USD",
        "APP_MODE",
        "ALLOWED_HOSTS",
    ],
)
def test_every_setting_is_named_in_the_example_env_file_with_an_empty_value(name: str) -> None:
    assert f"\n{name}=\n" in ENV_EXAMPLE.read_text()


def test_tests_ignore_the_developers_own_env_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / ".env").write_text("AI_OUTAGE=true\nLANGSMITH_TRACING=true\n")
    monkeypatch.chdir(tmp_path)

    settings = isolated_settings()

    assert settings.ai_outage is False
    assert settings.langsmith_tracing is False


def test_the_overall_ai_deadline_defaults_to_thirty_seconds(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """30 s since #184: a path's step texts, side by side, fit with room to spare."""
    monkeypatch.delenv("LLM_DEADLINE_SECONDS", raising=False)
    assert isolated_settings().llm_deadline_seconds == 30

    monkeypatch.setenv("LLM_DEADLINE_SECONDS", "")
    assert isolated_settings().llm_deadline_seconds == 30  # empty counts as unset


def test_a_hanging_primary_model_leaves_a_fallback_a_turn_under_the_default_deadline() -> None:
    settings = isolated_settings()

    assert settings.llm_timeout_seconds == 4
    assert settings.tavily_timeout_seconds == 5
    tries = settings.llm_max_retries + 1  # the provider SDK retries a timeout
    assert tries * settings.llm_timeout_seconds < settings.llm_deadline_seconds


@pytest.mark.parametrize("bad", ["0", "-1", "121"])
def test_the_overall_ai_deadline_is_bounded(monkeypatch: pytest.MonkeyPatch, bad: str) -> None:
    monkeypatch.setenv("LLM_DEADLINE_SECONDS", bad)

    with pytest.raises(ValidationError):
        isolated_settings()


@pytest.mark.parametrize(
    "values",
    [
        {"llm_timeout_seconds": 30},  # equal to the default deadline
        {"llm_timeout_seconds": 40},
        {"llm_timeout_seconds": 12},  # 2 x 12 s fits, but 3 tries x 12 s = 36 s do not
        {"llm_timeout_seconds": 10},  # 3 tries x 10 s = 30 s leave nothing for a fallback
        {"llm_deadline_seconds": 10},  # 3 tries x the default 4 s
        {"tavily_timeout_seconds": 30},
        {"tavily_timeout_seconds": 40},
        {"llm_deadline_seconds": 5, "tavily_timeout_seconds": 5},
        {"llm_deadline_seconds": 4},  # under the default per-call timeouts
    ],
)
def test_a_per_call_timeout_must_be_shorter_than_the_overall_deadline(
    values: dict[str, float],
) -> None:
    with pytest.raises(ValidationError, match="shorter than LLM_DEADLINE_SECONDS"):
        isolated_settings(**values)


def test_per_call_timeouts_shorter_than_the_deadline_are_accepted() -> None:
    settings = isolated_settings(
        llm_deadline_seconds=30, llm_timeout_seconds=9, tavily_timeout_seconds=10
    )
    no_retries = isolated_settings(llm_timeout_seconds=14, llm_max_retries=0)

    assert settings.llm_deadline_seconds == 30
    assert no_retries.llm_timeout_seconds == 14  # one try only


def test_the_env_example_names_the_overall_ai_deadline() -> None:
    assert "LLM_DEADLINE_SECONDS=\n" in ENV_EXAMPLE.read_text()


def test_a_key_pasted_among_the_fallback_models_is_not_repeated() -> None:
    with pytest.raises(ValidationError) as refused:
        isolated_settings(llm_fallbacks="openai:gpt-test, test-key")

    assert "LLM_FALLBACKS entry 2 is not provider:model" in str(refused.value)
    assert "test-key" not in str(refused.value)


def test_the_limits_on_paid_calls_have_defaults() -> None:
    limits = isolated_settings().limits

    assert (limits.path_steps, limits.enrichment_attempts) == (40, 5)


def test_an_enrichment_claim_outlives_the_ai_deadline() -> None:
    limits = isolated_settings(llm_deadline_seconds=100).limits

    assert limits.enrichment_lease > timedelta(seconds=100)


@pytest.mark.parametrize("name", ["max_path_steps", "max_enrichment_attempts"])
def test_a_limit_is_at_least_one(name: str) -> None:
    with pytest.raises(ValidationError):
        isolated_settings(**{name: 0})
