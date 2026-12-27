"""The session cookie is marked Secure only when SESSION_HTTPS_ONLY says the app runs on HTTPS."""

import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.main import create_app
from tests.conftest import LOCAL_URL


def session_cookie(settings: Settings) -> str:
    with TestClient(create_app(settings), base_url=LOCAL_URL) as client:
        response = client.get("/api/v1/session")
    cookie = response.headers.get("set-cookie", "")
    assert cookie.startswith("session="), "the answer sets no session cookie"
    return cookie.lower()


def test_by_default_the_session_cookie_also_works_over_plain_http(settings: Settings) -> None:
    assert "; secure" not in session_cookie(settings)


def test_with_https_only_the_session_cookie_is_secure(settings: Settings) -> None:
    assert "; secure" in session_cookie(settings.model_copy(update={"session_https_only": True}))


def test_the_switch_is_read_from_the_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SESSION_HTTPS_ONLY", "true")

    assert Settings(_env_file=None).session_https_only is True  # pyright: ignore[reportCallIssue]
