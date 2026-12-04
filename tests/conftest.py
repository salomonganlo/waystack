from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr

from app.config import Settings
from app.main import create_app

FAKE_SESSION_KEY = "test-key"


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    return Settings(
        database_url=f"sqlite:///{tmp_path / 'test.db'}",
        session_secret=SecretStr(FAKE_SESSION_KEY),
    )


@pytest.fixture
def client(settings: Settings) -> Iterator[TestClient]:
    """The app over a fresh temporary SQLite file; the context runs the lifespan."""
    with TestClient(create_app(settings)) as test_client:
        yield test_client
