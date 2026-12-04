from pathlib import Path

import pytest

from app.config import Settings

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


@pytest.mark.parametrize("name", ["SESSION_SECRET", "DATABASE_URL", "SKILL_GRAPH_PATH"])
def test_every_setting_is_named_in_the_example_env_file_with_an_empty_value(name: str) -> None:
    assert f"\n{name}=\n" in ENV_EXAMPLE.read_text()
