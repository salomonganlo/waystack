"""The public GitHub API, token optional: a developer's repos, read for detection clues."""

import asyncio
import logging
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Protocol

import httpx
from pydantic import BaseModel, TypeAdapter, ValidationError

from app.domain.github_import import READ_MANIFESTS, FailureCause, Repo, is_clue_file

logger = logging.getLogger(__name__)


class GitHubError(Exception):
    """GitHub did not serve a request; `cause` decides what the page says about it."""

    def __init__(self, cause: FailureCause = FailureCause.OTHER) -> None:
        super().__init__(cause)
        self.cause = cause


@dataclass(frozen=True, slots=True)
class GitHubScan:
    """The repos read for a username, and the cause of failure of each one left out."""

    repos: list[Repo]
    failures: tuple[FailureCause, ...] = ()


class GitHubClient(Protocol):
    @property
    def has_token(self) -> bool:
        """Whether a token is configured, so the page does not suggest setting one."""
        ...

    async def scan(self, username: str) -> GitHubScan:
        """Read the user's public repos for clues; raise a `GitHubError` when GitHub fails."""
        ...


class _RepoMeta(BaseModel):
    name: str
    full_name: str
    fork: bool
    default_branch: str
    pushed_at: datetime | None  # None for a repo that was never pushed to
    topics: list[str] = []


class _TreeEntry(BaseModel):
    path: str
    type: str
    size: int | None = None


class _Tree(BaseModel):
    tree: list[_TreeEntry]


_LISTING = TypeAdapter(list[_RepoMeta])
_LANGUAGES = TypeAdapter(dict[str, int])
MAX_REPOS = 30
# The most read of one answer: a longer one is dropped while it arrives. A list of 100 repos
# is about 600 kB, and 2 MB lists some 7,000 files; GitHub itself would send up to 7 MB.
MAX_MANIFEST_BYTES = 256_000
MAX_API_BYTES = 2_000_000


class _EmptyRepo(GitHubError):
    """409 from the trees endpoint: the repo has no commits yet, so no files."""


class _TooLarge(GitHubError):
    """The answer is longer than the app reads."""


def _is_github_api(url: httpx.URL) -> bool:
    """Whether `url` is at the origin `https://api.github.com`, the only one sent the token."""
    # httpx lower-cases the host and drops the scheme's default port.
    return (url.scheme, url.host, url.port, url.userinfo) == ("https", "api.github.com", None, b"")


async def _read(response: httpx.Response, most: int) -> bytes:
    """The body of a streamed answer; `_TooLarge` as soon as it passes `most` bytes. One that is
    compressed, though never asked for, is not read: a small part of it can unpack into more
    than `most` at once."""
    if response.headers.get("content-encoding", "identity").strip().lower() != "identity":
        raise GitHubError
    body = bytearray()
    async for chunk in response.aiter_bytes():
        body += chunk
        if len(body) > most:
            raise _TooLarge
    return bytes(body)


def _is_rate_limit(response: httpx.Response, text: str) -> bool:
    """GitHub's primary limit answers 403 or 429 with no requests remaining; a secondary one
    may send Retry-After, or only say so in its message. Any other 403 is a plain refusal."""
    if response.status_code == 429:
        return True
    return response.status_code == 403 and (
        response.headers.get("x-ratelimit-remaining") == "0"
        or "retry-after" in response.headers
        or "rate limit" in text.casefold()
    )


async def _failure_cause(response: httpx.Response) -> FailureCause:
    try:
        text = (await _read(response, MAX_API_BYTES)).decode(errors="replace")
    except GitHubError:  # not read: its status still says enough
        text = ""
    if _is_rate_limit(response, text):
        return FailureCause.RATE_LIMIT
    if response.status_code == 404:
        return FailureCause.NOT_FOUND
    return FailureCause.SERVER_ERROR if response.is_server_error else FailureCause.OTHER


class PublicGitHubClient:
    """Reads public data only; a token, when configured, raises the rate limit and nothing else."""

    def __init__(
        self,
        http: httpx.AsyncClient,
        *,
        api_url: str,
        raw_url: str,
        token: str | None = None,
        concurrency: int = 8,
    ) -> None:
        self._http = http
        self._api_url = api_url.rstrip("/")
        self._raw_url = raw_url.rstrip("/")
        self._token = token
        self._slots = asyncio.Semaphore(concurrency)

    @property
    def has_token(self) -> bool:
        return bool(self._token)

    async def scan(self, username: str) -> GitHubScan:
        try:
            listing = _LISTING.validate_json(
                await self._api(
                    f"/users/{username}/repos",
                    params={
                        "type": "owner",
                        "sort": "pushed",
                        "direction": "desc",
                        "per_page": 100,
                    },
                )
            )
        except ValidationError as exc:
            raise GitHubError from exc
        own = [(meta, meta.pushed_at) for meta in listing if not meta.fork and meta.pushed_at][
            :MAX_REPOS
        ]
        results = await asyncio.gather(
            *(self._repo(meta, pushed_at) for meta, pushed_at in own), return_exceptions=True
        )
        repos: list[Repo] = []
        failures: list[FailureCause] = []
        for result in results:
            match result:
                case Repo():
                    repos.append(result)
                case GitHubError():  # a repo GitHub would not serve is left out
                    failures.append(result.cause)
                case bug:
                    raise bug
        return GitHubScan(repos=repos, failures=tuple(failures))

    async def _repo(self, meta: _RepoMeta, pushed_at: datetime) -> Repo:
        async with self._slots:
            path = f"/repos/{meta.full_name}"
            try:
                languages = _LANGUAGES.validate_json(await self._api(f"{path}/languages"))
                entries = await self._tree(path, meta.default_branch)
            except ValidationError as exc:
                raise GitHubError from exc
            files = {
                entry.path: await self._manifest(meta, entry)
                for entry in entries
                if entry.type == "blob" and is_clue_file(entry.path)
            }
        if meta.pushed_at is None:  # never pushed: `scan` leaves these out
            raise _EmptyRepo
        return Repo(
            name=meta.name,
            pushed_at=meta.pushed_at,
            languages=languages,
            topics=tuple(meta.topics),
            files=files,
        )

    async def _tree(self, path: str, branch: str) -> list[_TreeEntry]:
        """The repo's files; of a very large repo only those at its root, where every clue
        file but the workflows is."""
        tree = f"{path}/git/trees/{branch}"
        try:
            try:
                body = await self._api(tree, params={"recursive": 1})
            except _TooLarge:
                body = await self._api(tree)
        except _EmptyRepo:
            return []
        return _Tree.model_validate_json(body).tree

    async def _manifest(self, meta: _RepoMeta, entry: _TreeEntry) -> str:
        """The content of a manifest whose dependencies are read; "" for any other file."""
        if entry.path not in READ_MANIFESTS or (entry.size or 0) > MAX_MANIFEST_BYTES:
            return ""
        url = f"{self._raw_url}/{meta.full_name}/{meta.default_branch}/{entry.path}"
        try:
            body = await self._get(url, headers={}, most=MAX_MANIFEST_BYTES)
            return body.decode(errors="replace")
        except GitHubError:
            return ""  # its presence still counts

    async def _api(self, path: str, params: Mapping[str, str | int] | None = None) -> bytes:
        url = httpx.URL(f"{self._api_url}{path}")
        headers = {"Accept": "application/vnd.github+json"}
        if self._token and _is_github_api(url):
            headers["Authorization"] = f"Bearer {self._token}"
        return await self._get(url, headers=headers, params=params, most=MAX_API_BYTES)

    async def _get(
        self,
        url: httpx.URL | str,
        *,
        headers: Mapping[str, str],
        params: Mapping[str, str | int] | None = None,
        most: int,
    ) -> bytes:
        """The body of the answer, of at most `most` bytes, or why GitHub did not give it."""
        # Uncompressed, so that a small answer cannot unpack into a huge one.
        headers = {**headers, "Accept-Encoding": "identity"}
        try:
            # A redirect is never followed, so it cannot carry the token to another host.
            async with self._http.stream(
                "GET", url, headers=headers, params=params, follow_redirects=False
            ) as response:
                if response.status_code == 200:
                    return await _read(response, most)
                if response.status_code == 409:
                    raise _EmptyRepo
                cause = await _failure_cause(response)
        except httpx.TimeoutException as exc:
            raise GitHubError(FailureCause.TIMEOUT) from exc
        except httpx.RequestError as exc:
            raise GitHubError from exc
        if cause in {FailureCause.SERVER_ERROR, FailureCause.OTHER}:
            logger.warning(
                "GitHub answered %s from %s", response.status_code, response.request.url.host
            )
        raise GitHubError(cause)
