"""A reload or a second tab during a market check or a product needs ranking does not pay for
it again: it waits and shows the same result (#261, D58). The pages and the JSON API behave
the same."""

import asyncio
from collections.abc import Callable
from concurrent.futures import Future, ThreadPoolExecutor
from typing import Any

import httpx2
from fastapi.testclient import TestClient
from langchain_core.runnables import Runnable, RunnableLambda
from pydantic import Field

from app.domain.market import SEARCH_GROUPS, PostSearch, PostSkill, PostSkills, Requirement
from app.domain.product_needs import ProductNeedsAnswer
from tests.acceptance.test_cap_agent import NOTICE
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
