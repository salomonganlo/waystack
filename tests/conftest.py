from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr

from app.config import Settings
from app.domain.github_import import Repo
from app.github import GitHubError, GitHubScan
from app.main import create_app
from app.web import get_github_client

FAKE_SESSION_KEY = "test-key"


@dataclass
class FakeGitHub:
    """Stands in for the public GitHub API: serves `repos`, or raises `error`."""

    repos: list[Repo] = field(default_factory=list[Repo])
    complete: bool = True
    error: GitHubError | None = None
    usernames: list[str] = field(default_factory=list[str])

    async def scan(self, username: str) -> GitHubScan:
        self.usernames.append(username)
        if self.error:
            raise self.error
        return GitHubScan(repos=self.repos, complete=self.complete)


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    return Settings(
        database_url=f"sqlite:///{tmp_path / 'test.db'}",
        session_secret=SecretStr(FAKE_SESSION_KEY),
    )


@pytest.fixture
def fake_github() -> FakeGitHub:
    return FakeGitHub()


@pytest.fixture
def client(settings: Settings, fake_github: FakeGitHub) -> Iterator[TestClient]:
    """The app over a fresh temporary SQLite file; the context runs the lifespan.

    GitHub is always the fake: no test reaches the network.
    """
    app = create_app(settings)
    app.dependency_overrides[get_github_client] = lambda: fake_github
    with TestClient(app) as test_client:
        yield test_client
