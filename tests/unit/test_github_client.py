"""The public GitHub client over a fake HTTP layer (`httpx.MockTransport`): never the network."""

import asyncio
from collections.abc import Callable
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.domain.github_import import Repo
from app.github import (
    GitHubError,
    GitHubRateLimited,
    GitHubScan,
    GitHubTimeout,
    GitHubUserNotFound,
    PublicGitHubClient,
)
from app.main import create_app

API = "https://api.github.com"
RAW = "https://raw.githubusercontent.com"
Handler = Callable[[httpx.Request], httpx.Response]


def repo_meta(
    name: str, *, fork: bool = False, pushed: str = "2025-06-01T10:00:00Z"
) -> dict[str, Any]:
    return {
        "name": name,
        "full_name": f"dev-example/{name}",
        "fork": fork,
        "default_branch": "main",
        "pushed_at": pushed,
        "topics": ["fastapi"],
    }


def tree(*paths: str) -> dict[str, Any]:
    return {"tree": [{"path": path, "type": "blob", "size": 100} for path in paths]}


class FakeGitHubHttp:
    """Routes requests like api.github.com and raw.githubusercontent.com; records them."""

    def __init__(self, listing: list[dict[str, Any]]) -> None:
        self.listing = listing
        self.trees: dict[str, dict[str, Any]] = {}
        self.raw: dict[str, str] = {}
        self.requests: list[httpx.Request] = []
        self.failures: dict[str, httpx.Response] = {}  # path fragment -> answer

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        for fragment, answer in self.failures.items():
            if fragment in request.url.path:
                return answer
        url = str(request.url.copy_with(query=None))
        if url == f"{API}/users/dev-example/repos":
            return httpx.Response(200, json=self.listing)
        if url.endswith("/languages"):
            return httpx.Response(200, json={"Python": 900, "HTML": 100})
        if "/git/trees/" in url:
            name = url.split("/")[5]
            return httpx.Response(200, json=self.trees.get(name, tree()))
        if url.startswith(RAW) and url in self.raw:
            return httpx.Response(200, text=self.raw[url])
        return httpx.Response(404, json={"message": "Not Found"})


def scan(http: Handler, *, token: str | None = None, username: str = "dev-example") -> GitHubScan:
    async def run() -> GitHubScan:
        async with httpx.AsyncClient(transport=httpx.MockTransport(http)) as client:
            github = PublicGitHubClient(client, api_url=API, raw_url=RAW, token=token)
            return await github.scan(username)

    return asyncio.run(run())


def test_reads_languages_topics_and_evidence_files_of_each_repo() -> None:
    http = FakeGitHubHttp([repo_meta("shop-api")])
    http.trees["shop-api"] = tree(
        "pyproject.toml", "Dockerfile", ".github/workflows/ci.yml", "src/app.py", "docs/README.md"
    )
    http.raw[f"{RAW}/dev-example/shop-api/main/pyproject.toml"] = "[project]\nname = 'shop'"

    result = scan(http)

    assert result.complete
    (repo,) = result.repos
    assert isinstance(repo, Repo)
    assert repo.name == "shop-api"
    assert repo.pushed_at.isoformat() == "2025-06-01T10:00:00+00:00"
    assert repo.languages == {"Python": 900, "HTML": 100}
    assert repo.topics == ("fastapi",)
    assert repo.files == {
        "pyproject.toml": "[project]\nname = 'shop'",
        "Dockerfile": "",
        ".github/workflows/ci.yml": "",
    }


def failing(response: httpx.Response | Exception) -> Handler:
    def handler(request: httpx.Request) -> httpx.Response:
        if isinstance(response, Exception):
            raise response
        return response

    return handler


@pytest.mark.parametrize(
    ("answer", "error"),
    [
        (httpx.Response(404, json={"message": "Not Found"}), GitHubUserNotFound),
        (httpx.Response(403, json={"message": "API rate limit exceeded"}), GitHubRateLimited),
        (httpx.Response(429), GitHubRateLimited),
        (httpx.Response(500), GitHubError),
        (httpx.Response(200, text="<html>not json</html>"), GitHubError),
        (httpx.ReadTimeout("slow"), GitHubTimeout),
        (httpx.ConnectError("no route"), GitHubError),
    ],
    ids=["404", "403", "429", "500", "not-json", "timeout", "network"],
)
def test_a_failing_user_listing_raises_a_friendly_github_error(
    answer: httpx.Response | Exception, error: type[GitHubError]
) -> None:
    with pytest.raises(error) as raised:
        scan(failing(answer))

    assert "by hand" in raised.value.message


def test_keeps_the_30_most_recently_pushed_own_repos_and_skips_forks() -> None:
    listing = [repo_meta("forked", fork=True)] + [repo_meta(f"repo-{i:02}") for i in range(35)]
    http = FakeGitHubHttp(listing)

    result = scan(http)

    assert [repo.name for repo in result.repos] == [f"repo-{i:02}" for i in range(30)]
    assert result.complete
    first = http.requests[0].url
    assert first.path == "/users/dev-example/repos"
    assert dict(first.params) == {
        "type": "owner",
        "sort": "pushed",
        "direction": "desc",
        "per_page": "100",
    }
    assert not any("forked" in str(request.url) for request in http.requests)


def test_sends_no_token_by_default_and_never_sends_one_to_raw_files() -> None:
    http = FakeGitHubHttp([repo_meta("shop-api")])
    http.trees["shop-api"] = tree("package.json")

    scan(http)
    unauthenticated = list(http.requests)
    http.requests.clear()
    scan(http, token="test-token")

    assert all("Authorization" not in request.headers for request in unauthenticated)
    for request in http.requests:
        is_api = request.url.host == "api.github.com"
        assert ("Authorization" in request.headers) is is_api


def test_a_repo_that_cannot_be_read_is_left_out_and_the_scan_marked_incomplete() -> None:
    http = FakeGitHubHttp([repo_meta("readable"), repo_meta("limited")])
    http.failures["/repos/dev-example/limited/"] = httpx.Response(403)

    result = scan(http)

    assert [repo.name for repo in result.repos] == ["readable"]
    assert not result.complete


def test_an_empty_repo_has_no_files_and_does_not_make_the_scan_incomplete() -> None:
    http = FakeGitHubHttp([repo_meta("empty")])
    http.failures["/git/trees/"] = httpx.Response(409, json={"message": "Git Repository is empty."})

    result = scan(http)

    assert result.complete
    assert result.repos[0].files == {}


def test_the_app_reads_github_through_the_public_client(settings: Settings) -> None:
    app = create_app(settings)

    with TestClient(app):
        assert isinstance(app.state.github_client, PublicGitHubClient)
