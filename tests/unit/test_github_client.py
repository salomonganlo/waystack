"""The public GitHub client over a fake HTTP layer (`httpx.MockTransport`): never the network."""

import asyncio
from collections.abc import AsyncIterator, Callable
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr

from app.config import Settings
from app.domain.github_import import FailureCause, Repo
from app.github import (
    MAX_API_BYTES,
    MAX_MANIFEST_BYTES,
    GitHubError,
    GitHubScan,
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
        self.failures: dict[str, httpx.Response | Exception] = {}  # path fragment -> answer

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        for fragment, answer in self.failures.items():
            if fragment in request.url.path:
                if isinstance(answer, Exception):
                    raise answer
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


def scan(
    http: Handler,
    *,
    token: str | None = None,
    api_url: str = API,
    follow_redirects: bool = False,
) -> GitHubScan:
    async def run() -> GitHubScan:
        async with httpx.AsyncClient(
            transport=httpx.MockTransport(http), follow_redirects=follow_redirects
        ) as client:
            github = PublicGitHubClient(client, api_url=api_url, raw_url=RAW, token=token)
            return await github.scan("dev-example")

    return asyncio.run(run())


def test_reads_languages_topics_and_clue_files_of_each_repo() -> None:
    http = FakeGitHubHttp([repo_meta("shop-api")])
    http.trees["shop-api"] = tree(
        "pyproject.toml", "Dockerfile", ".github/workflows/ci.yml", "src/app.py", "docs/README.md"
    )
    http.raw[f"{RAW}/dev-example/shop-api/main/pyproject.toml"] = "[project]\nname = 'shop'"

    result = scan(http)

    assert result.failures == ()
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


SECONDARY_LIMIT = {"message": "You have exceeded a secondary rate limit. Please wait."}
FAILURES = [
    pytest.param(
        httpx.Response(404, json={"message": "Not Found"}), FailureCause.NOT_FOUND, id="404"
    ),
    pytest.param(
        httpx.Response(403, headers={"x-ratelimit-remaining": "0"}),
        FailureCause.RATE_LIMIT,
        id="403-primary-limit",
    ),
    pytest.param(
        httpx.Response(429, headers={"x-ratelimit-remaining": "0"}),
        FailureCause.RATE_LIMIT,
        id="429-primary-limit",
    ),
    pytest.param(
        httpx.Response(403, headers={"retry-after": "60", "x-ratelimit-remaining": "41"}),
        FailureCause.RATE_LIMIT,
        id="403-secondary-limit-retry-after",
    ),
    pytest.param(
        httpx.Response(403, json=SECONDARY_LIMIT, headers={"x-ratelimit-remaining": "41"}),
        FailureCause.RATE_LIMIT,
        id="403-secondary-limit-message-only",
    ),
    pytest.param(httpx.Response(429), FailureCause.RATE_LIMIT, id="429-secondary-limit"),
    pytest.param(
        httpx.Response(
            403,
            json={"message": "Repository access blocked"},
            headers={"x-ratelimit-remaining": "41"},
        ),
        FailureCause.OTHER,
        id="403-ordinary",
    ),
    pytest.param(httpx.Response(401), FailureCause.OTHER, id="401"),
    pytest.param(httpx.Response(500), FailureCause.SERVER_ERROR, id="500"),
    pytest.param(httpx.Response(503), FailureCause.SERVER_ERROR, id="503"),
    pytest.param(
        httpx.Response(200, text="<html>not json</html>"), FailureCause.OTHER, id="not-json"
    ),
    pytest.param(httpx.ReadTimeout("slow"), FailureCause.TIMEOUT, id="timeout"),
    pytest.param(httpx.ConnectError("no route"), FailureCause.OTHER, id="network"),
]


@pytest.mark.parametrize(("answer", "cause"), FAILURES)
def test_a_refused_user_listing_raises_an_error_with_its_cause(
    answer: httpx.Response | Exception, cause: FailureCause
) -> None:
    with pytest.raises(GitHubError) as raised:
        scan(failing(answer))

    assert raised.value.cause is cause


@pytest.mark.parametrize(("answer", "cause"), FAILURES)
def test_a_repo_that_cannot_be_read_is_left_out_with_its_cause(
    answer: httpx.Response | Exception, cause: FailureCause
) -> None:
    http = FakeGitHubHttp([repo_meta("readable"), repo_meta("broken")])
    http.failures["/repos/dev-example/broken/"] = answer

    result = scan(http)

    assert [repo.name for repo in result.repos] == ["readable"]
    assert result.failures == (cause,)


def corrupt_gzip() -> httpx.Response:
    """An answer whose body cannot be decompressed: httpx fails while reading it."""
    return httpx.Response(
        200, headers={"Content-Encoding": "gzip"}, stream=httpx.ByteStream(b"not gzip")
    )


def test_a_corrupt_compressed_listing_is_an_unexpected_answer() -> None:
    with pytest.raises(GitHubError) as raised:
        scan(failing(corrupt_gzip()))

    assert raised.value.cause is FailureCause.OTHER


def test_a_corrupt_compressed_repo_answer_leaves_only_that_repo_out() -> None:
    http = FakeGitHubHttp([repo_meta("readable"), repo_meta("corrupt")])
    http.failures["/repos/dev-example/corrupt/"] = corrupt_gzip()

    result = scan(http)

    assert [repo.name for repo in result.repos] == ["readable"]
    assert result.failures == (FailureCause.OTHER,)


class EndlessBody(httpx.AsyncByteStream):
    """A body that never ends: it counts what was read of it."""

    def __init__(self) -> None:
        self.sent = 0

    async def __aiter__(self) -> AsyncIterator[bytes]:
        while self.sent < 50_000_000:  # far past every limit: a test must end
            self.sent += 65_536
            yield b" " * 65_536


@pytest.mark.parametrize("status", [200, 403, 500])
def test_an_answer_is_not_read_past_its_limit(status: int) -> None:
    body = EndlessBody()

    with pytest.raises(GitHubError):
        scan(failing(httpx.Response(status, stream=body)))

    assert body.sent <= MAX_API_BYTES + 65_536


@pytest.mark.parametrize("encoding", ["gzip", "br", "zstd", "identity, gzip"])
@pytest.mark.parametrize(
    ("status", "cause"), [(200, FailureCause.OTHER), (404, FailureCause.NOT_FOUND)]
)
def test_an_answer_compressed_unasked_is_not_read(
    status: int, cause: FailureCause, encoding: str
) -> None:
    """A small one could unpack into a huge one; its status still says why it was refused."""
    body = EndlessBody()
    answer = httpx.Response(status, headers={"Content-Encoding": encoding}, stream=body)

    with pytest.raises(GitHubError) as raised:
        scan(failing(answer))

    assert raised.value.cause is cause
    assert body.sent == 0


def test_an_answer_that_names_no_compression_is_read() -> None:
    headers = {"Content-Encoding": "Identity"}

    assert scan(failing(httpx.Response(200, headers=headers, text="[]"))).repos == []


def test_a_manifest_is_not_read_past_its_limit_whatever_its_listed_size() -> None:
    http = FakeGitHubHttp([repo_meta("shop-api")])
    http.trees["shop-api"] = tree("package.json")
    body = EndlessBody()
    http.failures["/shop-api/main/package.json"] = httpx.Response(200, stream=body)

    result = scan(http)

    assert body.sent <= MAX_MANIFEST_BYTES + 65_536
    assert result.failures == ()
    assert result.repos[0].files == {"package.json": ""}  # its presence still counts


def test_of_a_repo_with_too_many_files_the_root_is_read() -> None:
    http = FakeGitHubHttp([repo_meta("huge")])
    http.trees["huge"] = tree("pyproject.toml", "src")
    http.raw[f"{RAW}/dev-example/huge/main/pyproject.toml"] = "[project]"

    def handler(request: httpx.Request) -> httpx.Response:
        if "recursive" in request.url.params:
            return httpx.Response(200, stream=EndlessBody())
        return http(request)

    result = scan(handler)

    assert result.failures == ()
    assert result.repos[0].files == {"pyproject.toml": "[project]"}


def test_no_answer_is_asked_for_compressed() -> None:
    http = FakeGitHubHttp([repo_meta("shop-api")])

    scan(http)

    assert {request.headers["Accept-Encoding"] for request in http.requests} == {"identity"}


def test_each_unread_repo_keeps_its_own_cause() -> None:
    http = FakeGitHubHttp([repo_meta("limited"), repo_meta("gone"), repo_meta("readable")])
    http.failures["/repos/dev-example/limited/"] = httpx.Response(429)
    http.failures["/repos/dev-example/gone/"] = httpx.Response(404)

    result = scan(http)

    assert [repo.name for repo in result.repos] == ["readable"]
    assert result.failures == (FailureCause.RATE_LIMIT, FailureCause.NOT_FOUND)


def test_keeps_the_30_most_recently_pushed_own_repos_and_skips_forks() -> None:
    listing = [repo_meta("forked", fork=True)] + [repo_meta(f"repo-{i:02}") for i in range(35)]
    http = FakeGitHubHttp(listing)

    result = scan(http)

    assert [repo.name for repo in result.repos] == [f"repo-{i:02}" for i in range(30)]
    assert result.failures == ()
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


@pytest.mark.parametrize(
    ("api_url", "sent"),
    [
        ("https://api.github.com", True),
        ("https://api.github.com/", True),
        ("https://API.GitHub.com:443", True),
        ("https://api.github.com.example.com", False),
        ("https://api.github.com@example.com", False),
        ("https://user:@api.github.com", False),
        ("http://api.github.com", False),
        ("http://api.github.com:443", False),
        ("https://api.github.com:8443", False),
        ("https://github.example.com/api/v3", False),
        ("https://example.com/https://api.github.com", False),
    ],
)
def test_the_token_goes_only_to_the_github_api_origin(api_url: str, sent: bool) -> None:
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200, json=[])

    scan(handler, token="test-token", api_url=api_url)

    (request,) = requests
    assert (request.headers.get("Authorization") == "Bearer test-token") is sent
    assert ("test-token" in str(request.headers.raw)) is sent


@pytest.mark.parametrize(
    "location",
    [
        "https://example.com/repos",
        "http://api.github.com/repos",
        "https://api.github.com:8443/repos",
    ],
)
def test_a_redirect_never_carries_the_token_to_another_origin(location: str) -> None:
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(302, headers={"Location": location})

    with pytest.raises(GitHubError) as raised:
        scan(handler, token="test-token", follow_redirects=True)

    assert raised.value.cause is FailureCause.OTHER
    assert [request.url.host for request in requests] == ["api.github.com"]


def test_an_empty_repo_has_no_files_and_is_not_a_failure() -> None:
    http = FakeGitHubHttp([repo_meta("empty")])
    http.failures["/git/trees/"] = httpx.Response(409, json={"message": "Git Repository is empty."})

    result = scan(http)

    assert result.failures == ()
    assert result.repos[0].files == {}


@pytest.mark.parametrize(("token", "has_token"), [(None, False), ("test-token", True)])
def test_the_app_tells_whether_a_token_is_set(
    settings: Settings, token: str | None, has_token: bool
) -> None:
    app = create_app(settings.model_copy(update={"github_token": token and SecretStr(token)}))

    with TestClient(app):
        assert app.state.github_client.has_token is has_token


def test_the_app_reads_github_through_the_public_client(settings: Settings) -> None:
    app = create_app(settings)

    with TestClient(app):
        assert isinstance(app.state.github_client, PublicGitHubClient)
