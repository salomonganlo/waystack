"""`make check-env`: the env check loads `Settings` as the app does and reports problems by name."""

from pathlib import Path

import pytest

from app.config import Settings
from app.envcheck import main


@pytest.fixture(autouse=True)
def clean_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """No env file (cwd is an empty folder) and none of the app's variables set."""
    monkeypatch.chdir(tmp_path)
    for name in Settings.model_fields:
        monkeypatch.delenv(name.upper(), raising=False)


def test_a_non_numeric_timeout_fails_and_names_the_variable(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("LLM_TIMEOUT_SECONDS", "soon")

    code = main()

    assert code != 0
    assert "LLM_TIMEOUT_SECONDS" in capsys.readouterr().err


def test_an_unknown_provider_fails_and_names_the_variable(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("LLM_PROVIDER", "skynet")

    assert main() != 0
    assert "LLM_PROVIDER" in capsys.readouterr().err


def test_timeouts_that_do_not_fit_the_deadline_fail_and_name_the_variables(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("LLM_TIMEOUT_SECONDS", "10")
    monkeypatch.setenv("LLM_DEADLINE_SECONDS", "15")

    assert main() != 0
    err = capsys.readouterr().err
    assert "LLM_TIMEOUT_SECONDS" in err
    assert "LLM_DEADLINE_SECONDS" in err
    assert not err.startswith(":")


def test_no_secret_value_appears_in_the_output(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key-anthropic")
    monkeypatch.setenv("TAVILY_API_KEY", "test-key-tavily")
    monkeypatch.setenv("SESSION_SECRET", "test-key-session")
    monkeypatch.setenv("LLM_TIMEOUT_SECONDS", "soon")

    main()
    monkeypatch.delenv("LLM_TIMEOUT_SECONDS")
    main()

    output = "".join(capsys.readouterr())
    assert "test-key" not in output


def test_a_chosen_provider_without_its_key_fails_and_names_both_variables(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("LLM_PROVIDER", "openai")

    assert main() != 0
    err = capsys.readouterr().err
    assert "LLM_PROVIDER" in err
    assert "OPENAI_API_KEY" in err


def test_a_fresh_clone_with_no_env_file_passes_and_says_it_runs_in_fallback_mode(
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert main() == 0

    out = capsys.readouterr().out
    assert "no .env file" in out
    assert "ANTHROPIC_API_KEY" in out
    assert "TAVILY_API_KEY" in out
    assert "fallback mode" in out


def test_with_the_keys_set_there_is_nothing_to_warn_about(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    (tmp_path / ".env").write_text("")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")
    monkeypatch.setenv("TAVILY_API_KEY", "test-key")

    assert main() == 0

    out = capsys.readouterr().out
    assert "warning" not in out.lower()
    assert "fallback mode" not in out


def test_a_fallback_provider_without_its_key_is_a_warning_not_a_failure(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")
    monkeypatch.setenv("LLM_FALLBACKS", "openai:gpt-x")

    assert main() == 0
    assert "OPENAI_API_KEY" in capsys.readouterr().out


def test_sentry_is_opt_in_so_no_dsn_is_no_problem_but_a_bad_rate_is(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main() == 0
    out, err = capsys.readouterr()
    assert "SENTRY_DSN" not in out + err

    monkeypatch.setenv("SENTRY_TRACES_SAMPLE_RATE", "2")

    assert main() != 0
    assert "SENTRY_TRACES_SAMPLE_RATE" in capsys.readouterr().err
