import asyncio
import os
import re
import socket
import sqlite3
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from sqlite3 import dbapi2
from typing import Any, cast

import anthropic
import httpx2  # the HTTP client the Anthropic SDK is built on
import psycopg
import pytest
import sentry_sdk
from fastapi import FastAPI
from fastapi.testclient import TestClient
from langchain_core.callbacks import BaseCallbackHandler
from langchain_core.exceptions import OutputParserException
from langchain_core.language_models import BaseChatModel, LanguageModelInput
from langchain_core.messages import BaseMessage
from langchain_core.outputs import ChatResult
from langchain_core.prompt_values import PromptValue
from langchain_core.runnables import Runnable, RunnableLambda
from langsmith.schemas import LangSmithInfo
from langsmith.utils import get_env_var
from psycopg.conninfo import conninfo_to_dict
from pydantic import BaseModel, ConfigDict, Field, SecretStr
from sentry_sdk.envelope import Envelope
from sentry_sdk.transport import Transport
from sqlalchemy import NullPool
from sqlmodel import create_engine

from app.config import ModelChoice, Settings
from app.csrf import HEADER_NAME, SAFE_METHODS
from app.db import migrate_to_head
from app.domain.github_import import FailureCause, Repo
from app.domain.market import PostSearch, PostSkill, PostSkills, Requirement
from app.github import GitHubError, GitHubScan
from app.llm.factory import ChatModels, LangSmithTracing
from app.llm.paid_calls import CallMeter, LogMeter
from app.llm.tavily import SearchPosts
from app.main import create_app
from app.web import (
    get_chat_models,
    get_github_client,
    get_link_reader,
    get_resource_search,
    get_today,
)
from tests.databases import SERVER, TestRun, as_text, opens_a_test_database

FAKE_SESSION_KEY = "test-key"
LOCAL_URL = "http://localhost"  # local mode refuses the test client's own `testserver`


# A slow request shows it is working (#188): the element that sends it drops a second
# request and disables buttons while it runs, and its indicator (the next `data-busy`
# element) shows a spinner and a line of text.


def opening_tags(page: str, marker: str) -> list[str]:
    """Every opening tag of `page` that carries `marker` (an attribute or `name="value"`)."""
    return re.findall(rf"<[a-z]+\b[^>]*{marker}[^>]*>", page)


def busy_text(page: str, tag: str) -> str:
    """The text of the first busy indicator after the opening `tag` in `page`, with its
    spinner checked."""
    after = page[page.index(tag) + len(tag) :]
    found = re.search(r"\sdata-busy(?=[\s>=])(.*?)\sdata-busy-text[^>]*>([^<]*)<", after, re.S)
    assert found is not None, f"no busy indicator after {tag}"
    assert "animate-spin" in found.group(1)
    return found.group(2)


TODAY = date(2026, 12, 7)
TOKEN_META = re.compile(r'<meta name="csrf-token" content="([^"]+)"')


class CsrfTestClient(TestClient):
    """Sends the session's token, read from the page the app renders, with every
    state-changing request: the check stays on, as in a browser. A request that sets the
    token header itself is sent as it is; `send_token=False` sends none."""

    def __init__(self, app: FastAPI, *, send_token: bool = True) -> None:
        super().__init__(app, base_url=LOCAL_URL)
        self.send_token = send_token
        self._token: tuple[str | None, str] | None = None  # (session cookie, its token)

    def page_token(self) -> str:
        """The token of the current session, as the layout shows it; refetched only when
        the session cookie has changed since."""
        cookie = self.cookies.get("session")
        if self._token is None or cookie is None or self._token[0] != cookie:
            match = TOKEN_META.search(self.get("/").text)
            if match is None:
                raise LookupError("the page carries no CSRF token")
            self._token = (self.cookies.get("session"), match.group(1))
        return self._token[1]

    def request(  # pyright: ignore[reportIncompatibleMethodOverride]
        self, method: str, url: httpx2.URL | str, **kwargs: Any
    ) -> httpx2.Response:
        headers: dict[str, str] = dict(kwargs.pop("headers", None) or {})
        if self.send_token and method.upper() not in SAFE_METHODS and HEADER_NAME not in headers:
            headers[HEADER_NAME] = self.page_token()
        return super().request(method, url, headers=headers, **kwargs)


def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    """Keep the suite offline: `network` tests run only when `-m` selects them by name."""
    if "network" in (config.getoption("-m") or ""):
        return
    offline = pytest.mark.skip(reason="needs the internet: run with `-m network`")
    for item in items:
        if item.get_closest_marker("network"):
            item.add_marker(offline)


@dataclass
class FakeGitHub:
    """Stands in for the public GitHub API: serves `repos`, or raises `error`, after
    `meanwhile` ran (a concurrent request finishing while the scan is under way)."""

    repos: list[Repo] = field(default_factory=list[Repo])
    failures: tuple[FailureCause, ...] = ()
    has_token: bool = False
    error: GitHubError | None = None
    usernames: list[str] = field(default_factory=list[str])
    meanwhile: Callable[[], object] = lambda: None

    async def scan(self, username: str) -> GitHubScan:
        self.usernames.append(username)
        self.meanwhile()
        if self.error:
            raise self.error
        return GitHubScan(repos=self.repos, failures=self.failures)


@dataclass
class FakeLinkReader:
    """Stands in for Tavily Extract: answers with `response` (a raw Extract response, or
    the `{"error": ...}` the LangChain tool returns), or raises `error`."""

    response: object = None
    error: Exception | None = None
    urls: list[str] = field(default_factory=list[str])

    async def __call__(self, url: str) -> object:
        self.urls.append(url)
        if self.error:
            raise self.error
        return self.response


def extracted(url: str, page: str) -> dict[str, object]:
    """A successful Tavily Extract response for `url`."""
    return {"results": [{"url": url, "raw_content": page, "images": []}], "failed_results": []}


def use_link_reader(client: TestClient, reader: FakeLinkReader | None) -> None:
    """Serve `reader` in place of Tavily Extract; None = no Tavily key set."""
    app = cast(FastAPI, client.app)
    app.dependency_overrides[get_link_reader] = lambda: reader


class FakeChatModel(BaseChatModel):
    """Stands in for a provider's chat model: answers a structured call with the answer of
    `by_prompt` whose key the prompt holds (raising it when it is an exception), else with
    the one of `answer` and `answers`, if it has the requested schema; or raises `error`.
    Without an answer of that schema it fails as malformed output; with `no_answer` it
    answers None, as a provider does when the model skips the tool call. `received` keeps
    the text of each message it was sent."""

    model_config = ConfigDict(arbitrary_types_allowed=True)

    answer: BaseModel | None = None
    answers: list[BaseModel] = Field(default_factory=list[BaseModel])
    by_prompt: dict[str, BaseModel | Exception] = Field(
        default_factory=dict[str, BaseModel | Exception]
    )
    error: Exception | None = None
    no_answer: bool = False
    received: list[str] = Field(default_factory=list[str])

    @property
    def _llm_type(self) -> str:
        return "fake"

    def _generate(self, messages: list[BaseMessage], *args: Any, **kwargs: Any) -> ChatResult:
        raise NotImplementedError("only structured output is faked")

    def with_structured_output(  # pyright: ignore[reportIncompatibleMethodOverride]
        self, schema: Any, **kwargs: Any
    ) -> Runnable[LanguageModelInput, Any]:
        def respond(prompt: LanguageModelInput) -> Any:
            messages = prompt.to_messages() if isinstance(prompt, PromptValue) else prompt
            texts = [str(message.content) for message in cast(Sequence[BaseMessage], messages)]
            self.received.extend(texts)
            if self.error is not None:
                raise self.error
            if self.no_answer:
                return None
            text = "\n".join(texts)
            keyed = (answer for key, answer in self.by_prompt.items() if key in text)
            for answer in (*keyed, self.answer, *self.answers):
                if isinstance(answer, Exception):
                    raise answer
                if isinstance(answer, schema):
                    return answer
            raise malformed_output()

        return RunnableLambda(respond)


PROVIDER_REQUEST = httpx2.Request("POST", "https://api.anthropic.invalid/v1/messages")


def timeout_error() -> Exception:
    return anthropic.APITimeoutError(request=PROVIDER_REQUEST)


def server_error() -> Exception:
    return anthropic.InternalServerError(
        "raw provider text: overloaded",
        response=httpx2.Response(500, request=PROVIDER_REQUEST),
        body=None,
    )


def auth_error() -> Exception:
    return anthropic.AuthenticationError(
        "raw provider text: invalid x-api-key test-secret",
        response=httpx2.Response(401, request=PROVIDER_REQUEST),
        body=None,
    )


def malformed_output() -> Exception:
    return OutputParserException("raw provider text: not the requested JSON")


def use_chat_models(
    client: TestClient,
    *models: BaseChatModel,
    callbacks: tuple[BaseCallbackHandler, ...] = (),
    choices: tuple[ModelChoice, ...] = (),
    tracing: LangSmithTracing | None = None,
    outage: bool | None = None,
    meter: CallMeter | None = None,
) -> ChatModels:
    """Serve `models` as the configured chat models, primary first; none = no key set.
    `callbacks` record runs, `tracing` is LangSmith's, `choices` name each model; `outage`
    is the switch, by default the one the app was built with (`AI_OUTAGE`); `meter` hears of
    the calls, by default only a log. Every request
    is served the one instance returned, as the app serves its own `app.state.chat_models`."""
    app = cast(FastAPI, client.app)
    switched: bool = app.state.chat_models.outage if outage is None else outage
    chat_models = ChatModels(
        models, callbacks, choices, tracing, switched, meter=meter or LogMeter()
    )
    app.dependency_overrides[get_chat_models] = lambda: chat_models
    return chat_models


DEV_DATABASE_NAME = "waystack-dev.db"


@pytest.fixture(scope="session", autouse=True)
def never_the_dev_database() -> Iterator[None]:
    """A test that opens the developer's `waystack-dev.db` fails (D34): tests use a file
    of their own under `tmp_path`. Raw sqlite3 calls `sqlite3.connect`; SQLAlchemy and Alembic
    call `dbapi2.connect`: both are guarded. On Postgres (`psycopg.connect`), a test opens
    only a `waystack_test` database, and none at all without `TEST_DATABASE_URL` (#258).
    For the whole session, so that it is in place before any shared fixture connects."""
    real_connect = sqlite3.connect

    def connect(database: Any, *args: Any, **kwargs: Any) -> sqlite3.Connection:
        if isinstance(database, str | os.PathLike) and Path(database).name == DEV_DATABASE_NAME:
            raise AssertionError(f"a test opened the developer's {DEV_DATABASE_NAME}")
        return real_connect(database, *args, **kwargs)

    real_postgres = psycopg.connect

    def connect_postgres(conninfo: str = "", **kwargs: Any) -> psycopg.Connection[Any]:
        opened = conninfo_to_dict(conninfo) | kwargs
        if SERVER is None or not opens_a_test_database(opened):
            raise AssertionError(f"a test opened the Postgres database {opened.get('dbname')}")
        return real_postgres(conninfo, **kwargs)

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(psycopg, "connect", connect_postgres)
        patch.setattr(sqlite3, "connect", connect)
        patch.setattr(dbapi2, "connect", connect)  # SQLAlchemy and Alembic
        yield


@pytest.fixture(autouse=True)
def langsmith_isolation(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """Every test starts with no LangSmith or LangChain variable of the developer's shell
    (a test sets the ones it needs) and with `get_env_var`'s cache empty, so a result never
    depends on test order. No test reaches a LangSmith host: a client built anywhere in a
    test (they start a background thread that asks the API for its info) points at a name
    that never resolves, and a lookup of a real LangSmith host fails, and fails the test."""
    for variable in os.environ:
        if variable.startswith(("LANGSMITH_", "LANGCHAIN_")):
            monkeypatch.delenv(variable)
    for variable in ("LANGSMITH_ENDPOINT", "LANGCHAIN_ENDPOINT"):
        monkeypatch.setenv(variable, "http://langsmith.invalid")
    get_env_var.cache_clear()  # pyright: ignore[reportFunctionMemberAccess]
    looked_up: list[str] = []
    real_getaddrinfo = socket.getaddrinfo

    def getaddrinfo(host: str | bytes | None, *args: Any, **kwargs: Any) -> Any:
        if isinstance(host, str) and host.endswith("smith.langchain.com"):
            looked_up.append(host)
            raise socket.gaierror(socket.EAI_NONAME, "blocked: tests never reach LangSmith")
        return real_getaddrinfo(host, *args, **kwargs)

    monkeypatch.setattr(socket, "getaddrinfo", getaddrinfo)
    # What a client asks the API for on its first run: none, rather than a failed lookup.
    monkeypatch.setattr("langsmith.Client.info", LangSmithInfo())
    yield
    get_env_var.cache_clear()  # pyright: ignore[reportFunctionMemberAccess]
    assert looked_up == [], f"a test looked up the real LangSmith host: {looked_up}"


class FakeSentryTransport(Transport):
    """Where every Sentry client built in a test sends: nowhere; it keeps the events."""

    def __init__(self, options: dict[str, Any] | None = None) -> None:
        super().__init__(options)
        self.events: list[dict[str, Any]] = []
        self.spans: list[dict[str, Any]] = []

    def capture_envelope(self, envelope: Envelope) -> None:
        for item in envelope.items:
            if item.type == "span":
                self.spans.extend(cast(dict[str, Any], item.payload.json)["items"])
            elif item.get_event():
                self.events.append(cast(dict[str, Any], item.get_event()))


@pytest.fixture(autouse=True)
def sentry_transport(monkeypatch: pytest.MonkeyPatch) -> Iterator[FakeSentryTransport]:
    """No test sends to a real DSN: `SENTRY_*` of the developer's shell is dropped, and
    `sentry_sdk.init` always gets the fake transport, whatever DSN it is given. The client
    is closed after each test, so one test's Sentry never reports another's."""
    for variable in os.environ:
        if variable.startswith("SENTRY_"):
            monkeypatch.delenv(variable)
    transport = FakeSentryTransport()
    real_init = sentry_sdk.init

    def init(*args: Any, **kwargs: Any) -> Any:
        return real_init(*args, **{**kwargs, "transport": transport})

    monkeypatch.setattr(sentry_sdk, "init", init)
    yield transport
    sentry_sdk.get_client().close()
    sentry_sdk.get_global_scope().set_client(None)
    sentry_sdk.get_isolation_scope().set_client(None)
    sentry_sdk.get_current_scope().set_client(None)


def isolated_settings(**values: Any) -> Settings:
    """Settings from the code's defaults and `values`, never from the developer's own env
    file: an outage switch or tracing set there must not change what tests see."""
    return Settings(_env_file=None, **values)  # pyright: ignore[reportCallIssue]


@pytest.fixture(scope="session")
def postgres_run() -> Iterator[TestRun | None]:
    """This process's own databases on the Postgres server; None on SQLite."""
    if SERVER is None:
        yield None
        return
    with TestRun.on(SERVER) as run:
        yield run


@pytest.fixture(scope="session")
def migrated_template(postgres_run: TestRun | None) -> Iterator[str | None]:
    """On Postgres, the name of a database at the latest revision that tests copy."""
    if postgres_run is None:
        yield None
        return
    with postgres_run.database() as url:
        migrate_to_head(create_engine(url, poolclass=NullPool))
        assert url.database is not None
        yield url.database


@pytest.fixture
def empty_database_url(tmp_path: Path, postgres_run: TestRun | None) -> Iterator[str]:
    """A database of the test's own with no tables: a SQLite file, or one on Postgres."""
    if postgres_run is None:
        yield f"sqlite:///{tmp_path / 'test.db'}"
        return
    with postgres_run.database() as url:
        yield as_text(url)


@contextmanager
def _database_at_head(folder: Path, run: TestRun | None, template: str | None) -> Iterator[str]:
    """A new database to migrate to head: on Postgres it is there already."""
    if run is None or template is None:
        yield f"sqlite:///{folder / 'test.db'}"
        return
    with run.database(template) as url:
        yield as_text(url)


@pytest.fixture
def database_url(
    tmp_path: Path, postgres_run: TestRun | None, migrated_template: str | None
) -> Iterator[str]:
    """A database of the test's own, to migrate to head."""
    with _database_at_head(tmp_path, postgres_run, migrated_template) as url:
        yield url


@pytest.fixture(scope="module")
def module_database_url(
    tmp_path_factory: pytest.TempPathFactory,
    postgres_run: TestRun | None,
    migrated_template: str | None,
) -> Iterator[str]:
    """One database for all the tests of a module, to migrate to head: a test that changes it
    puts it back."""
    with _database_at_head(
        tmp_path_factory.mktemp("module"), postgres_run, migrated_template
    ) as url:
        yield url


@pytest.fixture
def settings(database_url: str) -> Settings:
    return isolated_settings(
        database_url=database_url,
        session_secret=SecretStr(FAKE_SESSION_KEY),
    )


@pytest.fixture
def fake_github() -> FakeGitHub:
    return FakeGitHub()


@pytest.fixture
def client(settings: Settings, fake_github: FakeGitHub) -> Iterator[CsrfTestClient]:
    """The app over a fresh temporary database; the context runs the lifespan.

    GitHub, the chat models and Tavily are always fakes: no test reaches the network or
    needs a key. Unless a test serves its own, no chat model or Tavily key is configured.
    """
    app = create_app(settings)
    app.dependency_overrides[get_github_client] = lambda: fake_github
    with CsrfTestClient(app) as test_client:
        use_chat_models(test_client)
        use_link_reader(test_client, None)
        use_resource_search(test_client, None)
        use_market_search(test_client, None)
        yield test_client


@pytest.fixture
def bare_client(settings: Settings) -> Iterator[CsrfTestClient]:
    """The app as `client`, but sending no CSRF token: for tests of the check itself."""
    with CsrfTestClient(create_app(settings), send_token=False) as test_client:
        use_chat_models(test_client)
        use_link_reader(test_client, None)
        use_resource_search(test_client, None)
        use_market_search(test_client, None)
        yield test_client


@dataclass
class FakeSearch:
    """Stands in for Tavily Search: answers every query with `response` (a raw search
    response, or what the LangChain tool returns on an error), or raises `error`."""

    response: object = None
    error: Exception | None = None
    queries: list[str] = field(default_factory=list[str])

    async def __call__(self, query: str) -> object:
        self.queries.append(query)
        if self.error:
            raise self.error
        return self.response


def found(results: Sequence[tuple[str, str]]) -> dict[str, object]:
    """A successful Tavily Search response listing `results` as (title, url)."""
    return {
        "query": "q",
        "results": [
            {"title": title, "url": url, "content": "…", "score": 0.9} for title, url in results
        ],
    }


def use_resource_search(client: TestClient, search: FakeSearch | None) -> None:
    """Serve `search` in place of Tavily Search; None = no Tavily key set."""
    app = cast(FastAPI, client.app)
    app.dependency_overrides[get_resource_search] = lambda: search


@dataclass
class FakeMarketSearch:
    """Stands in for the Tavily search of job posts: answers each search with the `results`
    whose host is among its `include_domains` (the fake's results are all on Greenhouse),
    or raises `error` (or the one of `errors_by_query`), after `delay` seconds. It keeps
    every `PostSearch` it was asked."""

    results: list[dict[str, object]] = field(default_factory=list[dict[str, object]])
    # Results for the searches whose query holds a key, in place of `results` (a domain).
    by_query: dict[str, list[dict[str, object]]] = field(
        default_factory=dict[str, list[dict[str, object]]]
    )
    error: Exception | None = None
    # The error raised for the searches whose query holds a key (a target company).
    errors_by_query: dict[str, Exception] = field(default_factory=dict[str, Exception])
    delay: float = 0.0
    # The delay of the searches whose query holds a key, in place of `delay`.
    delays_by_query: dict[str, float] = field(default_factory=dict[str, float])
    searches: list[PostSearch] = field(default_factory=list[PostSearch])

    async def __call__(self, search: PostSearch) -> object:
        self.searches.append(search)
        delay = next(
            (wait for key, wait in self.delays_by_query.items() if key in search.query),
            self.delay,
        )
        if delay:
            await asyncio.sleep(delay)
        if self.error:
            raise self.error
        for key, error in self.errors_by_query.items():
            if key in search.query:
                raise error
        return {
            "query": search.query,
            "results": [
                result
                for result in next(
                    (found for key, found in self.by_query.items() if key in search.query),
                    self.results,
                )
                if any(domain in str(result["url"]) for domain in search.include_domains)
            ],
        }

    @property
    def queries(self) -> list[str]:
        return [search.query for search in self.searches]


def job_post_results(
    count: int, mentions: dict[str, int], *, company: str = "company", score: float = 0.9
) -> list[dict[str, object]]:
    """`count` Greenhouse job posts by distinct companies; post number `i` names each skill
    of `mentions` whose number of posts is above `i`."""
    return [
        {
            "title": f"Backend Engineer {company}{i}",
            "url": f"https://boards.greenhouse.io/{company}{i}/jobs/{i}",
            "content": "We use " + ", ".join(skill for skill, n in mentions.items() if i < n),
            "score": score,
        }
        for i in range(count)
    ]


def hiring_page_results(
    company: str, count: int, skills: Sequence[str], *, score: float = 0.9
) -> list[dict[str, object]]:
    """`count` posts of `company` on its own Greenhouse hiring page, each asking for
    `skills`."""
    return [
        {
            "title": f"Job Application for Backend Engineer {i} at {company}",
            "url": f"https://job-boards.greenhouse.io/{company.casefold()}/jobs/{i}",
            "content": "We use " + ", ".join(skills),
            "score": score,
        }
        for i in range(count)
    ]


def demand_readings(count: int, mentions: dict[str, int]) -> dict[str, PostSkills]:
    """What a model that reads `job_post_results(count, mentions)` answers: post `i` asks
    (required) for each skill of `mentions` whose number of posts is above `i`. Keyed by the
    start of the post's text, so `by_post` finds each."""
    return {
        f"company{i} We use": PostSkills(
            skills=[
                PostSkill(name=skill, requirement=Requirement.REQUIRED)
                for skill, n in mentions.items()
                if i < n
            ]
        )
        for i in range(count)
    }


def use_market_search(client: TestClient, search: SearchPosts | None) -> None:
    """Serve `search` in place of the Tavily job post search; None = no Tavily key set.

    It replaces the app's own (as a key at startup would), not the dependency: the page
    reads it too, to say when the market search is off (#193)."""
    cast(FastAPI, client.app).state.market_search = search


@pytest.fixture
def today(client: TestClient) -> date:
    """The app's date fixed to `TODAY` (7 Dec 2026)."""
    cast(FastAPI, client.app).dependency_overrides[get_today] = lambda: TODAY
    return TODAY


class FakePostReader(BaseChatModel):
    """Stands in for the chat model that reads job posts: answers the call whose prompt holds
    a key of `by_post` with that `PostSkills` (else `default`), raises `error`, or sleeps
    `slow` seconds first when the prompt holds a key of `slow_for`. Another schema is
    answered from `by_prompt` (as `FakeChatModel` does), else `answers`. `received` keeps
    every job post prompt's text."""

    model_config = ConfigDict(arbitrary_types_allowed=True)

    default: PostSkills = Field(default_factory=lambda: PostSkills(skills=[]))
    by_post: dict[str, PostSkills] = Field(default_factory=dict[str, PostSkills])
    answers: list[BaseModel] = Field(default_factory=list[BaseModel])  # other schemas
    by_prompt: dict[str, BaseModel | Exception] = Field(  # as answers
        default_factory=dict[str, BaseModel | Exception]
    )
    error: Exception | None = None
    error_for: dict[str, Exception] = Field(default_factory=dict[str, Exception])
    slow_for: list[str] = Field(default_factory=list[str])
    slow: float = 30.0
    received: list[str] = Field(default_factory=list[str])

    @property
    def _llm_type(self) -> str:
        return "fake-post-reader"

    def _generate(self, messages: list[BaseMessage], *args: Any, **kwargs: Any) -> ChatResult:
        raise NotImplementedError("only structured output is faked")

    def with_structured_output(  # pyright: ignore[reportIncompatibleMethodOverride]
        self, schema: Any, **kwargs: Any
    ) -> Runnable[LanguageModelInput, Any]:
        async def respond(prompt: LanguageModelInput) -> Any:
            messages = prompt.to_messages() if isinstance(prompt, PromptValue) else prompt
            text = "\n".join(
                str(message.content) for message in cast(Sequence[BaseMessage], messages)
            )
            if schema is not PostSkills:
                keyed = (a for key, a in self.by_prompt.items() if key in text)
                return next((a for a in (*keyed, *self.answers) if isinstance(a, schema)), None)
            self.received.append(text)
            if any(key in text for key in self.slow_for):
                await asyncio.sleep(self.slow)
            if error := next((e for key, e in self.error_for.items() if key in text), None):
                raise error
            if self.error is not None:
                raise self.error
            return next((a for key, a in self.by_post.items() if key in text), self.default)

        def sync(prompt: LanguageModelInput) -> Any:
            raise NotImplementedError

        return RunnableLambda(sync, afunc=respond)
