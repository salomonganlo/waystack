"""An answer belongs to the question that was asked (#289): what the developer changes while a
market search or a product needs ranking runs. The pages and the JSON API behave the same."""

import asyncio
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

import httpx2
import pytest
from fastapi.testclient import TestClient
from langchain_core.runnables import RunnableLambda

from app.domain.market import PostSearch
from app.domain.product_needs import ProductNeedsAnswer
from tests.acceptance.test_api_market import with_project
from tests.acceptance.test_api_roadmaps import make_roadmap
from tests.conftest import (
    FakeChatModel,
    FakeMarketSearch,
    hiring_page_results,
    job_post_results,
    use_chat_models,
    use_market_search,
)

API = "/api/v1"
HTMX = {"HX-Request": "true"}


@dataclass(frozen=True, slots=True)
class Surface:
    """One way to use a roadmap: its pages, or the JSON API. `roadmap` is `/roadmaps/{id}`."""

    client: TestClient
    roadmap: str
    is_api: bool

    def _send(self, method: str, path: str, body: dict[str, Any] | None = None) -> httpx2.Response:
        if self.is_api:
            response = self.client.request(method, f"{API}{self.roadmap}{path}", json=body)
        else:
            response = self.client.request(method, f"{self.roadmap}{path}", data=body, headers=HTMX)
        assert response.status_code < 300, response.text
        return response

    def check_market(self) -> httpx2.Response:
        return self._send("POST", "/market")

    def aim_at(self, domain: str) -> None:
        if self.is_api:
            self._send("PUT", "/target-domain", {"target_domain": domain})
        else:
            self._send("POST", "/target-domain", {"domain": domain})

    def name_company(self, name: str, board: str) -> None:
        self._send("POST", "/target-companies", {"name": name, "board": board})

    def remove_company(self, company_id: int) -> None:
        if self.is_api:
            self._send("DELETE", f"/target-companies/{company_id}")
        else:
            self._send("POST", f"/target-companies/{company_id}/delete")

    def rank_needs(self) -> httpx2.Response:
        return self._send("POST", "/product-needs")

    def describe(self, description: str) -> None:
        if self.is_api:
            self._send("PUT", "/product-needs/description", {"description": description})
        else:
            self._send("POST", "/description", {"description": description})

    def stored(self, what: str) -> dict[str, Any]:
        """What is stored now, as the API reads it."""
        return self.client.get(f"{API}{self.roadmap}/{what}").json()


@pytest.fixture(params=[False, True], ids=["pages", "api"])
def is_api(request: pytest.FixtureRequest) -> bool:
    return request.param


@pytest.fixture
def role(client: TestClient, is_api: bool) -> Surface:
    """A role roadmap aimed at fintech."""
    url = make_roadmap(client, target_domain="fintech")
    return Surface(client, url.removeprefix(API), is_api)


@pytest.fixture
def project(client: TestClient, is_api: bool) -> Surface:
    return Surface(client, with_project(client).removeprefix(API), is_api)


def once(change: Callable[[], object]) -> Callable[[], object]:
    """`change`, the first time only."""
    left = [change]
    return lambda: left.pop()() if left else None


def search_that_runs(client: TestClient, during: str, change: Callable[[], object]) -> None:
    """Serve 25 posts for each domain, whose companies are named after it, and two for the
    company Medly on each job board. `change` runs once, in other requests, while the first
    search that names `during` waits for its answer."""
    search = FakeMarketSearch(
        by_query={
            "fintech": job_post_results(25, {"FastAPI": 25}, company="fintech"),
            "healthtech": job_post_results(25, {"Docker": 25}, company="healthtech"),
            "Medly": [
                *hiring_page_results("OldBoard", 2, ["Docker"]),
                *hiring_page_results("NewBoard", 2, ["Git"]),
            ],
        }
    )
    change = once(change)

    async def searching(asked: PostSearch) -> object:
        if during in asked.query:
            await asyncio.to_thread(change)
        return await search(asked)

    use_market_search(client, searching)


def post_companies(market: dict[str, Any]) -> set[str]:
    return {post["company"].casefold().rstrip("0123456789") for post in market["snapshot"]["posts"]}


def test_a_search_that_ends_before_the_new_domains_search_is_not_data_for_the_new_domain(
    client: TestClient, role: Surface
) -> None:
    search_that_runs(client, "fintech", lambda: role.aim_at("healthtech"))

    answer = role.check_market()

    between = role.stored("market")
    assert (between["snapshot"], between["needs_refresh"]) == (None, True)
    assert "fintech1" not in answer.text

    role.check_market()

    market = role.stored("market")
    assert (market["snapshot"]["target_domain"], market["needs_refresh"]) == ("healthtech", False)
    assert post_companies(market) == {"healthtech"}


def test_a_search_that_ends_after_the_new_domains_search_does_not_replace_its_data(
    client: TestClient, role: Surface
) -> None:
    def change() -> None:
        role.aim_at("healthtech")
        role.check_market()

    search_that_runs(client, "fintech", change)
    assert role.stored("path")["version"] == 1

    answer = role.check_market()

    market = role.stored("market")
    assert (market["snapshot"]["target_domain"], market["needs_refresh"]) == ("healthtech", False)
    assert post_companies(market) == {"healthtech"}
    assert "fintech1" not in answer.text and "healthtech1" in answer.text
    assert role.stored("path")["version"] == 2  # re-planned for healthtech only


def test_a_search_for_the_domain_the_roadmap_aims_at_again_is_stored(
    client: TestClient, role: Surface
) -> None:
    def there_and_back() -> None:
        role.aim_at("healthtech")
        role.aim_at("FinTech")

    search_that_runs(client, "fintech", there_and_back)

    role.check_market()

    market = role.stored("market")
    assert (market["snapshot"]["target_domain"], market["needs_refresh"]) == ("fintech", False)


def test_an_earlier_snapshot_stays_when_the_domain_changed_during_a_check(
    client: TestClient, role: Surface
) -> None:
    search_that_runs(client, "nothing", lambda: None)
    role.check_market()
    before = role.stored("market")["snapshot"]
    search_that_runs(client, "fintech", lambda: role.aim_at("healthtech"))

    role.check_market()

    market = role.stored("market")
    assert (market["snapshot"], market["needs_refresh"]) == (before, True)


def test_a_company_named_again_with_another_job_board_does_not_get_the_old_boards_posts(
    client: TestClient, role: Surface
) -> None:
    role.name_company("Medly", "oldboard")
    (old,) = role.stored("market")["target_companies"]

    def change() -> None:
        role.remove_company(old["id"])
        role.name_company("Medly", "newboard")

    search_that_runs(client, "Medly", change)

    role.check_market()

    (between,) = role.stored("market")["target_companies"]
    assert (between["board"], between["status"], between["posts"]) == ("newboard", "pending", [])

    role.check_market()

    (found,) = role.stored("market")["target_companies"]
    assert found["status"] == "found"
    assert {post["company"].casefold() for post in found["posts"]} == {"newboard"}


class RanksWhile(FakeChatModel):
    """Ranks FastAPI first for the clinic and Docker first for a shop. `change` runs once, in
    other requests, before the clinic's ranking is given."""

    change: Any = None

    def with_structured_output(self, schema: Any, **kwargs: Any) -> Any:
        async def rank(prompt: Any) -> object:
            if "A shop" in str(prompt):
                return ProductNeedsAnswer(needs=["Docker"])
            await asyncio.to_thread(self.change)
            return ProductNeedsAnswer(needs=["FastAPI"])

        return RunnableLambda(rank)


@pytest.mark.parametrize("ranked_during", [False, True], ids=["ends first", "ends last"])
def test_a_ranking_is_kept_only_for_the_description_it_was_asked_about(
    client: TestClient, project: Surface, ranked_during: bool
) -> None:
    def change() -> None:
        project.describe("A shop")
        if ranked_during:
            project.rank_needs()

    use_chat_models(client, RanksWhile(change=once(change)))

    project.rank_needs()

    needs = project.stored("product-needs")
    if not ranked_during:
        assert (needs["ranked_for"], needs["needs_refresh"]) == (None, True)
        project.rank_needs()
        needs = project.stored("product-needs")
    assert (needs["ranked_for"], needs["needs_refresh"]) == ("A shop", False)
    assert [skill["label"].split(" › ")[-1] for skill in needs["ranking"]] == ["Docker"]
