"""The AI budget through the HTTP seam (ADR 0005, D58): every kind of paid call, on the pages
and in the JSON API, is written down for the developer who asked, and one the budget refuses is
not made: the standard result shows, with the reason. The app is wired as at startup; only the
chat model's answers and Tavily's HTTP calls are fakes."""

import asyncio
import re
from collections.abc import Callable, Iterator
from datetime import UTC, datetime
from html import unescape
from typing import Any, cast

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from langchain_tavily._utilities import TavilyExtractAPIWrapper, TavilySearchAPIWrapper
from pydantic import SecretStr
from sqlmodel import Session, select

from app.config import Settings
from app.domain.budget import TOO_MANY_REQUESTS, CallStatus
from app.domain.enrichment import ChangeSummary
from app.domain.market import PostSkill, PostSkills, Requirement
from app.domain.product_needs import ProductNeedsAnswer
from app.llm.failures import CallRefused
from app.main import create_app
from app.models import LedgerEntry, PathVersion
from app.web import get_github_client
from tests.acceptance.test_api_evidence import DONE, first_step
from tests.acceptance.test_api_free_text_goals import CLINIC, FREE_TEXT, QUESTIONS, QUESTIONS_URL
from tests.acceptance.test_api_roadmaps import make_roadmap
from tests.acceptance.test_cap_agent import (
    ANTHROPIC,
    GOOD_RESULTS,
    INTERPRETATION,
    NOTICE,
    RETRY,
    STEPS,
    ask_questions,
    enrich,
    notice,
    open_free_text_goal,
    step_key,
    step_texts,
)
from tests.acceptance.test_cap_gap import add_to_gap
from tests.acceptance.test_cap_path import open_clinic_project, open_python_backend
from tests.acceptance.test_cap_profile import HTMX, create_developer
from tests.acceptance.test_cap_progress import EVIDENCE, submit_evidence
from tests.conftest import (
    CsrfTestClient,
    FakeChatModel,
    FakeGitHub,
    FakeLinkReader,
    FakeMarketSearch,
    FakeSearch,
    extracted,
    found,
    job_post_results,
    use_chat_models,
    use_link_reader,
    use_market_search,
    use_resource_search,
)

LINK = "https://example.com/my-api"
USED_UP = "your AI allowance for today is used up; it resets on "
NOTHING = "0.000001"  # an allowance no call fits in


class Budgeted:
    """The running app with a budget, and what reached the providers."""

    def __init__(self, client: CsrfTestClient, model: FakeChatModel, sent: list[object]) -> None:
        self.client, self.model, self.sent = client, model, sent
        # Called in a thread with "posts" or "resources" while each Tavily search is awaited.
        self.while_searching: Callable[[str], object] = lambda _: None

    @property
    def calls_made(self) -> int:
        return len(self.model.received) + len(self.sent)

    def rows[T](self, table: type[T]) -> list[T]:
        with Session(cast(FastAPI, self.client.app).state.engine) as session:
            return list(session.exec(select(table)).all())


type Start = Callable[..., Budgeted]


@pytest.fixture
def start(
    settings: Settings, fake_github: FakeGitHub, monkeypatch: pytest.MonkeyPatch
) -> Iterator[Start]:
    sent: list[object] = []
    started: list[CsrfTestClient] = []
    apps: list[Budgeted] = []

    async def search(self: object, **asked: Any) -> object:
        sent.append(asked)
        hosts = cast(list[str], asked["include_domains"] or [])
        await asyncio.to_thread(apps[-1].while_searching, "posts" if hosts else "resources")
        if not hosts:
            return found(GOOD_RESULTS) | {"usage": {"credits": 1}}
        posts = job_post_results(5, {"Docker": 5}) if "greenhouse.io" in hosts else []
        return {"results": posts, "usage": {"credits": 1}}

    async def extract(self: object, **asked: Any) -> object:
        sent.append(asked)
        return extracted(LINK, "My API") | {"usage": {"credits": 1}}

    monkeypatch.setattr(TavilySearchAPIWrapper, "raw_results_async", search)
    monkeypatch.setattr(TavilyExtractAPIWrapper, "raw_results_async", extract)

    def run(**budget: str) -> Budgeted:
        values = settings.model_dump() | {"tavily_api_key": SecretStr("test-key")} | budget
        app = create_app(Settings(_env_file=None, **values))  # pyright: ignore[reportCallIssue]
        app.dependency_overrides[get_github_client] = lambda: fake_github
        client = CsrfTestClient(app)
        client.__enter__()
        started.append(client)
        model = FakeChatModel(
            by_prompt=step_texts(range(1, STEPS + 2)),
            answers=[
                QUESTIONS,
                ChangeSummary(summary="Elixir was added."),
                INTERPRETATION,
                DONE,
                ProductNeedsAnswer(needs=["Docker"]),
                PostSkills(skills=[PostSkill(name="Docker", requirement=Requirement.REQUIRED)]),
            ],
        )
        use_chat_models(client, model, choices=(ANTHROPIC,), meter=app.state.chat_models.meter)
        apps.append(Budgeted(client, model, sent))
        return apps[-1]

    yield run
    for client in started:
        client.__exit__(None, None, None)


# --- One request for every kind of paid call ---


def page_questions(client: TestClient) -> str:
    create_developer(client)
    return ask_questions(client).text


def page_goal(client: TestClient) -> str:
    create_developer(client)
    return open_free_text_goal(client)


def page_market(client: TestClient) -> str:
    return client.post(f"{open_python_backend(client)}/market", headers=HTMX).text


def page_text(client: TestClient) -> str:
    """The text of a path just re-planned, so with a summary of the change."""
    path = open_python_backend(client)
    add_to_gap(client, path, "Elixir")
    return enrich(client, client.get(path).text).text


def page_review(client: TestClient) -> str:
    page = client.get(open_python_backend(client)).text
    return submit_evidence(client, page, 1, link=LINK).text


def page_needs(client: TestClient) -> str:
    return client.post(f"{open_clinic_project(client)}/product-needs", headers=HTMX).text


def api_questions(client: TestClient) -> dict[str, Any]:
    create_developer(client)
    return client.post(QUESTIONS_URL, json=CLINIC).json()


def api_goal(client: TestClient) -> dict[str, Any]:
    create_developer(client)
    return client.post(FREE_TEXT, json=CLINIC).json()


def api_market(client: TestClient) -> dict[str, Any]:
    return client.post(f"{make_roadmap(client)}/market").json()


def api_text(client: TestClient) -> dict[str, Any]:
    url = make_roadmap(client)
    client.get(f"{url}/path")  # plans version 1
    add_to_gap(client, url.removeprefix("/api/v1"), "Elixir")
    return client.post(f"{url}/path/enrichment").json()


def api_review(client: TestClient) -> dict[str, Any]:
    _, url = first_step(client, make_roadmap(client))
    return client.post(url, json={"text": EVIDENCE, "link": LINK}).json()


def api_needs(client: TestClient) -> dict[str, Any]:
    create_developer(client)
    made = client.post(FREE_TEXT, json=CLINIC)
    return client.post(f"{made.headers['location']}/product-needs").json()


PAGES: dict[str, tuple[Callable[[TestClient], str], set[str]]] = {
    "questions": (page_questions, {"ask_follow_ups"}),
    "goal": (page_goal, {"interpret_goal"}),
    "market": (page_market, {"search_posts", "market_post"}),
    "text": (page_text, {"write_step_text", "find_resources", "summarize_changes"}),
    "review": (page_review, {"read_link", "review"}),
    "needs": (page_needs, {"interpret_goal", "rank_product_needs"}),
}
API: dict[str, tuple[Callable[[TestClient], dict[str, Any]], set[str]]] = {
    "questions": (api_questions, {"ask_follow_ups"}),
    "goal": (api_goal, {"interpret_goal"}),
    "market": (api_market, {"search_posts", "market_post"}),
    "text": (api_text, {"write_step_text", "find_resources", "summarize_changes"}),
    "review": (api_review, {"read_link", "review"}),
    "needs": (api_needs, {"interpret_goal", "rank_product_needs"}),
}


@pytest.mark.parametrize("ask", [*PAGES.values(), *API.values()])
def test_every_paid_call_is_written_down_for_the_developer_who_asked(
    start: Start, ask: tuple[Callable[[TestClient], object], set[str]]
) -> None:
    app = start(site_budget_day_usd="0.80", ai_allowance_day_usd="0.80")
    request, kinds = ask

    request(app.client)

    entries = app.rows(LedgerEntry)
    assert {entry.kind for entry in entries} == kinds
    assert {entry.developer_id for entry in entries} == {1}
    assert CallStatus.RESERVED not in {entry.status for entry in entries}
    assert all(entry.cost and entry.reserved for entry in entries)
    assert len({entry.request_id for entry in entries}) == (
        2 if "rank_product_needs" in kinds else 1
    )


@pytest.mark.parametrize("name", PAGES)
def test_a_refused_call_shows_the_standard_result_and_the_reason_on_the_page(
    start: Start, name: str
) -> None:
    app = start(ai_allowance_day_usd=NOTHING)

    page = unescape(PAGES[name][0](app.client))

    assert NOTICE in notice(page)
    assert USED_UP in notice(page)
    assert (app.calls_made, app.rows(LedgerEntry)) == (0, [])


@pytest.mark.parametrize("name", API)
def test_a_refused_call_gives_the_standard_result_and_the_reason_in_the_api(
    start: Start, name: str
) -> None:
    app = start(ai_allowance_day_usd=NOTHING)

    answer = API[name][0](app.client)

    assert USED_UP in answer["ai_unavailable"]["reason"]
    assert (app.calls_made, app.rows(LedgerEntry)) == (0, [])


def test_the_sites_budget_refuses_a_developer_who_has_allowance_left(start: Start) -> None:
    app = start(site_budget_month_usd=NOTHING, ai_allowance_month_usd="0.35")

    answer = api_questions(app.client)

    assert answer["ai_unavailable"]["reason"].startswith(
        "Waystack's AI budget for this month is used up; it resets on 1 "
    )


def test_without_a_budget_the_calls_are_only_written_down(start: Start) -> None:
    app = start()

    assert api_questions(app.client)["ai_unavailable"] is None

    assert [entry.kind for entry in app.rows(LedgerEntry)] == ["ask_follow_ups"]


# --- Parts of an answer ---


def reason(page: str) -> str:
    found = re.search(r"Reason: (.*?)\.</span>", unescape(notice(page)))
    assert found, "the notice gives no reason"
    return found[1]


def test_posts_the_budget_did_not_let_the_ai_read_are_counted_by_keyword_and_say_why(
    start: Start,
) -> None:
    app = start(ai_allowance_day_usd="0.0241")  # the three searches, and no post
    page = page_market(app.client)

    assert "AI unavailable: counted by keyword match (your AI allowance for today" in reason(page)
    assert len(app.sent) == 3


def test_a_target_company_the_budget_did_not_let_the_app_search_says_why(
    client: TestClient, today: object
) -> None:
    path = open_python_backend(client)
    client.post(f"{path}/target-companies", data={"name": "CareLink"}, headers=HTMX)
    refused = CallRefused("your AI allowance is used up")
    search = FakeMarketSearch(job_post_results(3, {}), errors_by_query={"CareLink": refused})
    use_market_search(client, search)

    page = client.post(f"{path}/market", headers=HTMX).text

    assert "target company search unavailable (your AI allowance is used up)" in reason(page)


LINK_NOT_READ = "the review did not read your link: your AI allowance is used up"


@pytest.fixture
def no_link_read(client: TestClient) -> TestClient:
    """The budget lets the AI review the evidence, but not the app read its link."""
    use_link_reader(client, FakeLinkReader(error=CallRefused("your AI allowance is used up")))
    use_chat_models(client, FakeChatModel(answer=DONE))
    return client


def test_a_link_the_budget_did_not_let_the_app_read_keeps_the_review_and_says_why(
    no_link_read: TestClient,
) -> None:
    client = no_link_read

    page = submit_evidence(client, client.get(open_python_backend(client)).text, 1, link=LINK).text

    assert reason(page) == LINK_NOT_READ
    assert "The AI review is incomplete." in notice(page)
    assert "standard result" not in notice(page)  # the review is the AI's own
    assert 'data-verdict="done"' in page


def test_the_api_says_too_why_the_link_was_not_read(no_link_read: TestClient) -> None:
    answer = api_review(no_link_read)

    assert (answer["verdict"], answer["link_read"]) == ("done", False)
    assert answer["ai_unavailable"] == {"reason": LINK_NOT_READ}


# --- Enrichment attempts, and requests in a short time ---


def test_an_attempt_the_budget_refused_is_not_one_of_the_five(start: Start) -> None:
    app = start(ai_allowance_day_usd=NOTHING)
    page = app.client.get(open_python_backend(app.client)).text

    for _ in range(7):
        page = enrich(app.client, page).text
        assert RETRY in page

    [version] = app.rows(PathVersion)
    assert (version.enrichment_attempts, version.enrichment_claimed_until) == (0, None)


def test_a_reason_that_stopped_both_the_text_and_the_searches_is_said_once(
    client: TestClient,
) -> None:
    refused = CallRefused("your AI allowance is used up")
    texts = step_texts(range(1, STEPS + 1)) | {step_key(STEPS): refused}
    use_chat_models(client, FakeChatModel(by_prompt=texts))
    use_resource_search(client, FakeSearch(error=refused))

    page = enrich(client, client.get(open_python_backend(client)).text).text

    assert reason(page) == (
        f"1 of {STEPS} steps kept their standard text (your AI allowance is used up)"
    )


def test_an_attempt_that_paid_for_a_part_counts(start: Start) -> None:
    app = start(ai_allowance_day_usd="0.01")

    page = page_text(app.client)

    assert USED_UP in notice(page)
    assert app.calls_made > 0
    assert [version.enrichment_attempts for version in app.rows(PathVersion)] == [0, 1]


def test_a_third_market_check_in_a_minute_is_refused_and_a_review_is_not(start: Start) -> None:
    app = start(ai_allowance_day_usd="100")
    url = make_roadmap(app.client)

    checks = [app.client.post(f"{url}/market").json() for _ in range(3)]

    assert [check["ai_unavailable"] for check in checks] == [
        None,
        None,
        {"reason": TOO_MANY_REQUESTS},
    ]
    assert checks[2]["snapshot"] == checks[1]["snapshot"]
    _, evidence = first_step(app.client, url)
    assert app.client.post(evidence, json={"text": EVIDENCE}).json()["verdict"] == "done"


def test_a_reservation_is_made_in_utc(start: Start) -> None:
    app = start()
    api_questions(app.client)

    [entry] = app.rows(LedgerEntry)
    assert entry.reserved_at.tzinfo is UTC
    assert abs((datetime.now(UTC) - entry.reserved_at).total_seconds()) < 60
