"""The public GitHub API, read without a token: a developer's repos as detection evidence."""

import asyncio
import logging
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Protocol

import httpx
from pydantic import BaseModel, TypeAdapter, ValidationError

from app.domain.github_import import READ_MANIFESTS, Repo, is_evidence_file

logger = logging.getLogger(__name__)


class GitHubError(Exception):
    """GitHub could not answer; `str(error)` is a friendly message to show on the page."""

    default_message = "GitHub could not be reached. You can still add your skills by hand."

    def __init__(self) -> None:
        super().__init__(self.default_message)


class GitHubUserNotFound(GitHubError):
    default_message = (
        "No public GitHub user has that username. Check the spelling, or add your skills by hand."
    )


class GitHubRateLimited(GitHubError):
    default_message = (
        "GitHub is limiting requests from this server right now. Try again in a while,"
        " or add your skills by hand."
    )


class GitHubTimeout(GitHubError):
    default_message = "GitHub took too long to answer. Try again, or add your skills by hand."


@dataclass(frozen=True, slots=True)
class GitHubScan:
    """The repos read for a username; `complete` is False when some could not be read."""

    repos: list[Repo]
    complete: bool = True


class GitHubClient(Protocol):
    async def scan(self, username: str) -> GitHubScan:
        """Read the user's public repos as evidence; raise a `GitHubError` when GitHub fails."""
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
_RATE_LIMITED = frozenset({403, 429})
MAX_REPOS = 30
MAX_MANIFEST_BYTES = 256_000


class _NotFound(GitHubError):
    """404: the user, repo or file does not exist (or is not public)."""


class _EmptyRepo(GitHubError):
    """409 from the trees endpoint: the repo has no commits yet, so no files."""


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
        self._api_headers = {"Accept": "application/vnd.github+json"}
        if token:
            self._api_headers["Authorization"] = f"Bearer {token}"
        self._slots = asyncio.Semaphore(concurrency)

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
        except _NotFound as exc:
            raise GitHubUserNotFound from exc
        except ValidationError as exc:
            raise GitHubError from exc
        own = [(meta, meta.pushed_at) for meta in listing if not meta.fork and meta.pushed_at][
            :MAX_REPOS
        ]
        results = await asyncio.gather(
            *(self._repo(meta, pushed_at) for meta, pushed_at in own), return_exceptions=True
        )
        for result in results:  # a repo GitHub would not serve is left out; a bug is not
            if isinstance(result, BaseException) and not isinstance(result, GitHubError):
                raise result
        repos = [result for result in results if isinstance(result, Repo)]
        return GitHubScan(repos=repos, complete=len(repos) == len(own))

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
                if entry.type == "blob" and is_evidence_file(entry.path)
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
        try:
            body = await self._api(f"{path}/git/trees/{branch}", params={"recursive": 1})
        except _EmptyRepo:
            return []
        return _Tree.model_validate_json(body).tree

    async def _manifest(self, meta: _RepoMeta, entry: _TreeEntry) -> str:
        """The content of a manifest whose dependencies are read; "" for any other file."""
        if entry.path not in READ_MANIFESTS or (entry.size or 0) > MAX_MANIFEST_BYTES:
            return ""
        url = f"{self._raw_url}/{meta.full_name}/{meta.default_branch}/{entry.path}"
        try:
            return (await self._get(url, headers={})).decode(errors="replace")
        except GitHubError:
            return ""  # its presence still counts

    async def _api(self, path: str, params: Mapping[str, str | int] | None = None) -> bytes:
        return await self._get(f"{self._api_url}{path}", headers=self._api_headers, params=params)

    async def _get(
        self,
        url: str,
        *,
        headers: Mapping[str, str],
        params: Mapping[str, str | int] | None = None,
    ) -> bytes:
        try:
            response = await self._http.get(url, headers=headers, params=params)
        except httpx.TimeoutException as exc:
            raise GitHubTimeout from exc
        except httpx.TransportError as exc:
            raise GitHubError from exc
        match response.status_code:
            case 200:
                return response.content
            case status if status in _RATE_LIMITED:
                raise GitHubRateLimited
            case 404:
                raise _NotFound
            case 409:
                raise _EmptyRepo
            case status:
                logger.warning("GitHub answered %s from %s", status, response.request.url.host)
                raise GitHubError
