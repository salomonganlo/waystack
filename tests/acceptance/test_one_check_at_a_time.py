"""A reload or a second tab during a market check or a product needs ranking does not pay for
it again: it waits and shows the same result (#261, D58). The pages and the JSON API behave
the same."""

import asyncio
import time
from collections.abc import Callable
from concurrent.futures import Future, ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from html import unescape
from typing import Any, cast

import httpx2
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from langchain_core.runnables import Runnable, RunnableLambda
from pydantic import Field
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlmodel import Session

from app.domain.market import SEARCH_GROUPS, PostSearch, PostSkill, PostSkills, Requirement
from app.domain.product_needs import ProductNeedsAnswer
from app.models import Developer, Roadmap
from app.roadmaps import Roadmaps
from app.running_checks import claim_check
from tests.acceptance.test_cap_agent import NOTICE, notice
from tests.acceptance.test_changed_while_searching import Surface
from tests.acceptance.test_changed_while_searching import is_api as is_api
from tests.acceptance.test_changed_while_searching import project as project
from tests.acceptance.test_changed_while_searching import role as role
from tests.conftest import (
    FakeChatModel,
    FakeMarketSearch,
    job_post_results,
    server_error,
    use_chat_models,
    use_market_search,
)

ONE_SEARCH = len(SEARCH_GROUPS)
LONG_ENOUGH = 1.0  # for the second request to arrive and to look at least once


class SecondRequest:
    """Sends a request, once, while the first one waits for its answer."""

    def __init__(self, send: Callable[[], httpx2.Response]) -> None:
        self.send, self.sent = send, list[Future[httpx2.Response]]()
        self.pool = ThreadPoolExecutor(max_workers=1)

    async def arrives(self) -> None:
        if not self.sent:
            self.sent.append(self.pool.submit(self.send))
        await asyncio.sleep(LONG_ENOUGH)

    def answer(self) -> httpx2.Response:
        [sent] = self.sent
        return sent.result(timeout=20)


class RankingMeanwhile(FakeChatModel):
    """Ranks after `second` arrived; the first `failures` rankings fail."""

    second: Any = None
    failures: int = 0
    asked: list[object] = Field(default_factory=list[object])

    def with_structured_output(  # pyright: ignore[reportIncompatibleMethodOverride]
        self, schema: Any, **kwargs: Any
    ) -> Runnable[Any, Any]:
        answering = super().with_structured_output(schema, **kwargs)

        async def respond(prompt: Any) -> Any:
            self.asked.append(prompt)
            fails = len(self.asked) <= self.failures
            await self.second.arrives()
            if fails:
                raise server_error()
            return await answering.ainvoke(prompt)

        return RunnableLambda(respond)


def market_answered_while(
    client: TestClient, second: SecondRequest, failures: int = 0
) -> list[PostSearch]:
    """Serve 25 posts, after `second` arrived; the first `failures` searches fail. Returns
    the searches made."""
    search = FakeMarketSearch(job_post_results(25, {"Docker": 25}))

    async def searching(asked: PostSearch) -> object:
        response = await search(asked)
        fails = len(search.searches) <= failures
        await second.arrives()
        if fails:
            raise server_error()
        return response

    use_market_search(client, searching)
    docker = PostSkill(name="Docker", requirement=Requirement.REQUIRED)
    use_chat_models(client, FakeChatModel(answer=PostSkills(skills=[docker])))
    return search.searches


def test_a_second_request_during_a_market_check_shows_its_result_without_searching_again(
    client: TestClient, role: Surface
) -> None:
    second = SecondRequest(role.check_market)
    searches = market_answered_while(client, second)
    assert role.stored("path")["version"] == 1

    first, other = role.check_market(), second.answer()

    assert len(searches) == ONE_SEARCH
    for answer in (first, other):
        assert "company1" in answer.text
        assert NOTICE not in answer.text
        assert "could not be checked yet" not in answer.text
    assert role.stored("path")["version"] == 2  # planned once for the market
    if role.is_api:
        assert other.json() == first.json()


def test_a_second_request_after_a_failed_check_makes_its_own(
    client: TestClient, role: Surface
) -> None:
    second = SecondRequest(role.check_market)
    searches = market_answered_while(client, second, failures=ONE_SEARCH)

    first, other = role.check_market(), second.answer()

    assert "search unavailable" in first.text
    assert "company1" in other.text and "search unavailable" not in other.text
    assert len(searches) == 2 * ONE_SEARCH


def test_a_check_after_an_answered_one_searches_again(client: TestClient, role: Surface) -> None:
    search = FakeMarketSearch(job_post_results(25, {"Docker": 25}))
    use_market_search(client, search)

    role.check_market()
    role.check_market()

    assert len(search.searches) == 2 * ONE_SEARCH


def test_a_second_request_during_a_ranking_shows_its_result_without_asking_again(
    client: TestClient, project: Surface
) -> None:
    second = SecondRequest(project.rank_needs)
    model = RankingMeanwhile(answer=ProductNeedsAnswer(needs=["Docker"]), second=second)
    use_chat_models(client, model)

    first, other = project.rank_needs(), second.answer()

    assert len(model.asked) == 1
    assert NOTICE not in other.text
    assert project.stored("product-needs")["needs_refresh"] is False
    if project.is_api:
        assert other.json() == first.json()
        assert other.json()["ranking"]


def test_a_second_ranking_after_a_failed_one_asks_itself(
    client: TestClient, project: Surface
) -> None:
    second = SecondRequest(project.rank_needs)
    model = RankingMeanwhile(answer=ProductNeedsAnswer(needs=["Docker"]), second=second, failures=1)
    use_chat_models(client, model)

    project.rank_needs()
    second.answer()

    assert len(model.asked) == 2
    assert project.stored("product-needs")["needs_refresh"] is False


# --- What the waiting request says, and a check that breaks ---


STILL_RUNNING = "another request is still at it; try again in a minute"


def notice_or_reason(answer: httpx2.Response, surface: Surface) -> str:
    """The reason as the surface shows it; empty without one."""
    if surface.is_api:
        return (answer.json()["ai_unavailable"] or {}).get("reason", "")
    return unescape(notice(answer.text)) if 'id="ai-notice"' in answer.text else ""


def test_a_waiting_request_says_too_what_the_first_one_could_not_do(
    client: TestClient, role: Surface
) -> None:
    second = SecondRequest(role.check_market)
    market_answered_while(client, second)
    use_chat_models(client, FakeChatModel(error=server_error()))

    first, other = role.check_market(), second.answer()

    assert "counted by keyword match" in notice_or_reason(first, role)
    assert notice_or_reason(other, role) == notice_or_reason(first, role)


def held(
    client: TestClient, surface: Surface, brief_of: Callable[[Roadmaps, Roadmap], Any]
) -> None:
    """Another request holds the claim of the surface's check, and never ends it."""
    app = cast(FastAPI, client.app)
    with Session(app.state.engine) as session:
        roadmap = session.get_one(Roadmap, int(surface.roadmap.rsplit("/", 1)[1]))
        developer = session.get_one(Developer, roadmap.developer_id)
        roadmaps = Roadmaps(session, app.state.skill_graph, developer)
        brief = brief_of(roadmaps, roadmap)
        assert roadmap.id is not None
        claim_check(session, roadmap.id, brief, datetime.now(UTC), timedelta(minutes=1))
    app.state.llm_deadline_seconds = 0.05


def test_a_market_check_that_gives_up_waiting_says_so(client: TestClient, role: Surface) -> None:
    templates = cast(FastAPI, client.app).state.goal_templates
    role.name_company("CareLink", "")

    held(client, role, lambda roadmaps, roadmap: roadmaps.market_brief(roadmap, templates))
    answer = role.check_market()

    assert STILL_RUNNING in notice_or_reason(answer, role)
    assert "could not be searched" not in answer.text  # nobody knows yet


def test_a_ranking_that_gives_up_waiting_says_so(client: TestClient, project: Surface) -> None:
    held(client, project, Roadmaps.needs_brief)

    assert STILL_RUNNING in notice_or_reason(project.rank_needs(), project)


def broken_once(monkeypatch: pytest.MonkeyPatch, store: str) -> None:
    """The first call of the `Roadmaps` method fails in the database."""
    real, failures = getattr(Roadmaps, store), [1]

    def storing(self: Roadmaps, *args: Any, **kwargs: Any) -> object:
        if failures:
            failures.pop()
            self.session.exec(text("SELECT * FROM no_such_table"))  # pyright: ignore
        return real(self, *args, **kwargs)

    monkeypatch.setattr(Roadmaps, store, storing)


def test_a_market_check_that_could_not_be_stored_lets_the_next_one_run_at_once(
    client: TestClient, role: Surface, monkeypatch: pytest.MonkeyPatch
) -> None:
    use_market_search(client, FakeMarketSearch(job_post_results(25, {"Docker": 25})))
    broken_once(monkeypatch, "store_market")
    with pytest.raises(DBAPIError):
        role.check_market()

    started = time.monotonic()
    answer = role.check_market()

    assert time.monotonic() - started < 5
    assert "company1" in answer.text


def test_a_ranking_that_could_not_be_stored_lets_the_next_one_run_at_once(
    client: TestClient, project: Surface, monkeypatch: pytest.MonkeyPatch
) -> None:
    use_chat_models(client, FakeChatModel(answer=ProductNeedsAnswer(needs=["Docker"])))
    broken_once(monkeypatch, "store_product_needs")
    with pytest.raises(DBAPIError):
        project.rank_needs()

    started = time.monotonic()
    project.rank_needs()

    assert time.monotonic() - started < 5
    assert project.stored("product-needs")["needs_refresh"] is False
