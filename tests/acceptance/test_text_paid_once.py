"""The text and resources of a step are paid for once (#261): an answer that re-plans the path
while the AI writes, such as the job market check of a first visit, does not ask for them again
for the new path version."""

import asyncio
import threading
import time
from collections.abc import Callable, Iterator
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass, field, replace
from datetime import timedelta
from typing import cast

import httpx2
import pytest
from fastapi import FastAPI, Request
from fastapi.testclient import TestClient
from sqlalchemy import event

from app.domain.enrichment import ChangeSummary
from app.domain.market import PostSearch
from app.domain.product_needs import ProductNeedsAnswer
from app.models import PathVersion
from app.roadmaps import Roadmaps
from tests.acceptance.test_ai_call_limits import set_attempts
from tests.acceptance.test_api_roadmaps import make_roadmap, problem_type
from tests.acceptance.test_cap_agent import (
    ENRICHMENT_URL,
    GOOD_RESULTS,
    RETRY,
    STEPS,
    enrich,
    resource_sources,
    step_prompts,
    step_texts,
    summary_prompts,
    text_sources,
)
from tests.acceptance.test_cap_gap import rows, undo_url
from tests.acceptance.test_cap_path import (
    DEMAND,
    open_clinic_project,
    open_python_backend,
    path_version,
    search_posts,
)
from tests.acceptance.test_cap_profile import HTMX
from tests.acceptance.test_cap_progress import complete
from tests.conftest import (
    FakeChatModel,
    demand_readings,
    found,
    opening_tags,
    timeout_error,
    use_chat_models,
    use_market_search,
    use_resource_search,
)

PATIENCE = 120.0  # seconds: only a test that hangs ever waits for so long


def asks_by_itself(markup: str) -> bool:
    return any(ENRICHMENT_URL.search(tag) for tag in opening_tags(markup, 'hx-trigger="load"'))


@pytest.fixture(autouse=True)
def check_again_at_once(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("app.api.enrichment.CHECK_AGAIN_SECONDS", 0.01, raising=False)


class Waiting:
    """The requests seen to have found that they may not write the text yet: they wait for an
    earlier version's, or were refused the claim. Each is known by its own `Roadmaps`."""

    def __init__(self) -> None:
        self._seen: list[Roadmaps] = []
        self._changed = threading.Condition()

    def note(self, roadmaps: Roadmaps) -> None:
        with self._changed:
            if not any(roadmaps is seen for seen in self._seen):
                self._seen.append(roadmaps)
            self._changed.notify_all()

    def for_one_more(self, ask: Callable[[], Future[httpx2.Response]]) -> Future[httpx2.Response]:
        """`ask`, then block until that request waits, or has its answer: from then on it has
        had its chance to pay again, if nothing stops it."""
        with self._changed:
            before = len(self._seen)
            asked = ask()
            asked.add_done_callback(self._answered)
            assert self._changed.wait_for(
                lambda: asked.done() or len(self._seen) > before, timeout=PATIENCE
            )
        return asked

    def _answered(self, _: Future[httpx2.Response]) -> None:
        with self._changed:
            self._changed.notify_all()


@pytest.fixture
def waiting(monkeypatch: pytest.MonkeyPatch) -> Waiting:
    waiting = Waiting()
    claim, waits = Roadmaps.claim_enrichment, Roadmaps.waits_for_earlier_version

    def noted_claim(
        roadmaps: Roadmaps, version: PathVersion, *, counted: bool = True
    ) -> int | None:
        attempt = claim(roadmaps, version, counted=counted)
        if attempt is None:
            waiting.note(roadmaps)
        return attempt

    def noted_wait(roadmaps: Roadmaps, version: PathVersion) -> bool:
        waits_for_it = waits(roadmaps, version)
        if waits_for_it:
            waiting.note(roadmaps)
        return waits_for_it

    monkeypatch.setattr(Roadmaps, "claim_enrichment", noted_claim)
    monkeypatch.setattr(Roadmaps, "waits_for_earlier_version", noted_wait)
    return waiting


@dataclass
class SearchWhile:
    """A resource search that answers after `meanwhile` ran, once, in other requests."""

    meanwhile: Callable[[], object]
    queries: list[str] = field(default_factory=list[str])

    async def __call__(self, query: str) -> object:
        self.queries.append(query)
        if len(self.queries) == 1:
            await asyncio.to_thread(self.meanwhile)
        return found(GOOD_RESULTS)


@dataclass
class Visit:
    """A roadmap page, whose AI and search calls are counted."""

    client: TestClient
    roadmap: str
    pool: ThreadPoolExecutor
    model: FakeChatModel
    search: SearchWhile
    waiting: Waiting
    asked: list[Future[httpx2.Response]] = field(default_factory=list[Future[httpx2.Response]])

    def while_writing(self, do: Callable[[], object]) -> None:
        self.search.meanwhile = do

    def page(self) -> str:
        return self.client.get(self.roadmap).text

    def post(self, path: str, **data: str) -> str:
        """A click or a page's own request; the text a new path version asks for by itself is
        asked for at the same time, as the page does."""
        response = self.client.post(f"{self.roadmap}/{path}", data=data, headers=HTMX)
        assert response.status_code == 200, response.text
        self.ask_as_the_page_does(response.text)
        return response.text

    def ask_as_the_page_does(self, markup: str) -> None:
        if asks_by_itself(markup):
            self.asked.append(
                self.waiting.for_one_more(lambda: self.pool.submit(enrich, self.client, markup))
            )

    def answers(self) -> list[str]:
        """The answers to the text requests a re-plan made."""
        return [asked.result(timeout=PATIENCE).text for asked in self.asked]

    def paid(self) -> tuple[int, int, int]:
        """The calls made: step texts, resource searches, summaries."""
        return (
            len(step_prompts(self.model)),
            len(self.search.queries),
            len(summary_prompts(self.model)),
        )


@pytest.fixture
def pool() -> Iterator[ThreadPoolExecutor]:
    with ThreadPoolExecutor() as pool:
        yield pool


def visiting(client: TestClient, pool: ThreadPoolExecutor, waiting: Waiting, roadmap: str) -> Visit:
    search_posts(client)
    # What happens "while the AI writes" happens inside a search, so no time limit of the app
    # may end that search on a slow machine.
    state = cast(FastAPI, client.app).state
    state.tavily_timeout_seconds = state.llm_deadline_seconds = PATIENCE
    state.limits = replace(state.limits, enrichment_lease=timedelta(seconds=2 * PATIENCE))
    model = FakeChatModel(
        answers=[
            ChangeSummary(summary="Demand moved your steps."),
            ProductNeedsAnswer(needs=["Docker", "PostgreSQL"]),
        ],
        by_prompt={**step_texts(range(1, STEPS + 2)), **demand_readings(26, DEMAND)},
    )
    search = SearchWhile(lambda: None)
    use_chat_models(client, model)
    use_resource_search(client, search)  # pyright: ignore[reportArgumentType]
    return Visit(client, roadmap, pool, model, search, waiting)


@pytest.fixture
def role(client: TestClient, pool: ThreadPoolExecutor, waiting: Waiting) -> Visit:
    return visiting(client, pool, waiting, open_python_backend(client))


@pytest.fixture
def project(client: TestClient, pool: ThreadPoolExecutor, waiting: Waiting) -> Visit:
    return visiting(client, pool, waiting, open_clinic_project(client))


def assert_all_written(markup: str, version: str) -> None:
    assert path_version(markup) == version
    assert (text_sources(markup), resource_sources(markup)) == ({"ai"}, {"ai"})


# --- A first visit: the text and the order are asked for together ----------------------------


@pytest.mark.parametrize(("goal", "order"), [("role", "market"), ("project", "product-needs")])
def test_an_order_that_arrives_while_the_ai_writes_pays_for_no_step_twice(
    request: pytest.FixtureRequest, goal: str, order: str
) -> None:
    visit: Visit = request.getfixturevalue(goal)
    page = visit.page()
    steps = len(rows(page, "data-step"))
    visit.while_writing(lambda: visit.post(order))

    enrich(visit.client, page)

    (answer,) = visit.answers()
    assert_all_written(answer, "2")
    assert visit.paid() == (steps, steps, 1)


@pytest.mark.parametrize(("goal", "order"), [("role", "market"), ("project", "product-needs")])
def test_an_order_that_arrives_after_the_text_pays_for_the_summary_alone(
    request: pytest.FixtureRequest, goal: str, order: str
) -> None:
    visit: Visit = request.getfixturevalue(goal)
    page = visit.page()
    steps = len(rows(page, "data-step"))
    enrich(visit.client, page)

    visit.post(order)

    (answer,) = visit.answers()
    assert_all_written(answer, "2")
    assert visit.paid() == (steps, steps, 1)


# --- The text never waits for the order, so nothing that happens to it can stop the text -----


async def failing_search(_: PostSearch) -> object:
    raise timeout_error()


@pytest.mark.parametrize("search", [failing_search, None], ids=["fails", "no key"])
def test_the_text_is_written_once_whatever_becomes_of_the_market_check(
    role: Visit, search: Callable[[PostSearch], object] | None
) -> None:
    use_market_search(role.client, search)  # pyright: ignore[reportArgumentType]
    page = role.page()
    role.while_writing(lambda: role.post("market"))

    answer = enrich(role.client, page).text

    assert_all_written(answer, "1")
    assert role.paid() == (STEPS, STEPS, 0)


def test_the_text_is_written_when_the_market_check_is_never_answered(role: Visit) -> None:
    answer = enrich(role.client, role.page()).text

    assert_all_written(answer, "1")


# --- What else can change the path while the AI writes ----------------------------------------


def test_a_gap_change_while_the_ai_writes_pays_for_the_new_step_alone(role: Visit) -> None:
    page = role.page()
    role.while_writing(lambda: role.post("additions", name="Elixir", level="Beginner"))

    enrich(role.client, page)

    (answer,) = role.answers()
    assert_all_written(answer, "2")
    assert role.paid() == (STEPS + 1, STEPS + 1, 1)


def test_a_completed_step_while_the_ai_writes_pays_for_no_step_twice(role: Visit) -> None:
    page = role.page()
    role.while_writing(
        lambda: role.ask_as_the_page_does(complete(role.client, page, position=1).text)
    )

    enrich(role.client, page)

    (answer,) = role.answers()
    assert_all_written(answer, "2")
    assert role.paid() == (STEPS, STEPS, 1)


def test_of_two_re_plans_while_the_ai_writes_only_the_last_is_enriched(role: Visit) -> None:
    page = role.page()

    def two_changes() -> None:
        role.post("market")
        role.post("additions", name="Elixir", level="Beginner")

    role.while_writing(two_changes)

    enrich(role.client, page)

    replaced, answer = role.answers()
    assert path_version(replaced) == "3"  # its page part is gone; it says what is current
    assert_all_written(answer, "3")
    assert role.paid() == (STEPS + 1, STEPS + 1, 1)


def test_a_new_target_domain_while_the_ai_writes_pays_for_no_step_twice(role: Visit) -> None:
    page = role.page()

    def aim_elsewhere() -> None:
        role.post("target-domain", domain="healthtech")
        role.post("market")

    role.while_writing(aim_elsewhere)

    enrich(role.client, page)

    role.answers()
    assert_all_written(role.page(), "2")
    assert role.paid() == (STEPS, STEPS, 1)


def test_a_reload_or_a_second_tab_while_a_new_version_waits_pays_nothing_more(
    role: Visit,
) -> None:
    page = role.page()

    def market_then_reload() -> None:
        role.post("market")
        role.ask_as_the_page_does(role.page())

    role.while_writing(market_then_reload)

    enrich(role.client, page)

    role.answers()
    assert_all_written(role.page(), "2")
    assert role.paid() == (STEPS, STEPS, 1)


def test_what_the_earlier_version_could_not_get_is_asked_for_again(role: Visit) -> None:
    page = role.page()

    role.model.error = timeout_error()
    role.while_writing(lambda: role.post("market"))
    enrich(role.client, page)
    role.answers()
    role.model.error = None

    answer = enrich(role.client, role.page()).text

    assert_all_written(answer, "2")
    assert len(role.search.queries) == STEPS  # these had succeeded the first time


def test_a_version_whose_earlier_request_died_offers_to_check_again_and_starts_after_the_claim(
    role: Visit, monkeypatch: pytest.MonkeyPatch
) -> None:
    role.page()
    set_attempts(role.client, 1, claimed_for=timedelta(minutes=1))
    role.client.app.state.llm_deadline_seconds = 0.05  # type: ignore[attr-defined]
    markup = role.client.post(f"{role.roadmap}/market", headers=HTMX).text
    assert asks_by_itself(markup)

    waited = enrich(role.client, markup).text

    assert "data-enrichment-running" in waited and not asks_by_itself(waited)
    assert role.paid() == (0, 0, 0)

    set_attempts(role.client, 0, claimed_for=timedelta(seconds=-1))
    role.client.app.state.llm_deadline_seconds = PATIENCE  # type: ignore[attr-defined]
    assert_all_written(enrich(role.client, waited).text, "2")


def test_a_refusal_whose_reason_has_just_ended_is_no_failure(
    role: Visit, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Version 2 is refused; version 1 stores its answer before version 2 looks why."""
    page = role.page()
    refused, stored = threading.Event(), threading.Event()
    claim, waits = Roadmaps.claim_enrichment, Roadmaps.waits_for_earlier_version

    def refused_while_the_first_ends(
        roadmaps: Roadmaps, version: PathVersion, *, counted: bool = True
    ) -> int | None:
        attempt = claim(roadmaps, version, counted=counted)
        if attempt is None:
            refused.set()
            assert stored.wait(PATIENCE)
        return attempt

    def claimed_since(roadmaps: Roadmaps, version: PathVersion) -> bool:
        return refused.is_set() and waits(roadmaps, version)  # the first look is too early

    monkeypatch.setattr(Roadmaps, "claim_enrichment", refused_while_the_first_ends)
    monkeypatch.setattr(Roadmaps, "waits_for_earlier_version", claimed_since)

    def market_until_refused() -> None:
        role.post("market")
        assert refused.wait(PATIENCE)

    role.while_writing(market_until_refused)
    enrich(role.client, page)
    stored.set()

    (answer,) = role.answers()
    assert_all_written(answer, "2")
    assert RETRY not in answer
    assert role.paid() == (STEPS, STEPS, 1)


def test_waiting_only_reads(role: Visit) -> None:
    page = role.page()
    engine = cast(FastAPI, role.client.app).state.engine
    written: list[str] = []

    def watch(_conn: object, _cursor: object, statement: str, *_: object) -> None:
        if statement.startswith(("UPDATE", "INSERT", "DELETE")) or "FOR NO KEY" in statement:
            written.append(statement)

    def market_then_watch_the_wait() -> None:
        role.post("market")  # it returns while version 2 waits
        event.listen(engine, "before_cursor_execute", watch)
        time.sleep(0.2)
        event.remove(engine, "before_cursor_execute", watch)

    role.while_writing(market_then_watch_the_wait)

    enrich(role.client, page)

    role.answers()
    assert written == []


def test_a_page_that_has_gone_away_stops_waiting_and_pays_nothing(
    role: Visit, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def gone(_: Request) -> bool:
        return True

    monkeypatch.setattr(Request, "is_disconnected", gone)
    page = role.page()
    role.while_writing(lambda: role.post("market"))

    enrich(role.client, page)

    role.answers()
    assert role.paid() == (STEPS, STEPS, 0)  # version 2's summary is left for the next visit


# --- What is carried over ----------------------------------------------------------------------


def test_links_not_searched_without_a_key_are_searched_when_the_skill_comes_back(
    role: Visit,
) -> None:
    use_resource_search(role.client, None)
    page = role.post("additions", name="Elixir", level="Beginner")
    role.answers()
    undo = undo_url(page, "add", "Elixir")
    role.ask_as_the_page_does(role.client.post(undo, headers=HTMX).text)
    role.answers()
    use_resource_search(role.client, role.search)  # pyright: ignore[reportArgumentType]

    role.post("additions", name="Elixir", level="Beginner")

    role.answers()
    (query,) = role.search.queries
    assert query.startswith("Elixir")


# --- The JSON API ----------------------------------------------------------------------------


def test_an_api_client_that_asks_for_both_at_once_is_told_to_wait_and_pays_once(
    client: TestClient, pool: ThreadPoolExecutor, waiting: Waiting
) -> None:
    url = make_roadmap(client)
    visit = visiting(client, pool, waiting, url)
    seen: list[object] = []

    def check_the_market_and_ask_again() -> None:
        assert client.post(f"{url}/market").status_code == 200
        refused = client.post(f"{url}/path/enrichment")
        seen.extend((refused.status_code, problem_type(refused)))
        seen.append(client.get(f"{url}/path").json()["enrichment"])

    visit.while_writing(check_the_market_and_ask_again)

    first = client.post(f"{url}/path/enrichment").json()
    second = client.post(f"{url}/path/enrichment").json()

    assert seen == [409, "enrichment-running", "running"]
    assert (first["version"], first["enrichment"]) == (2, "open")
    assert second["enrichment"] == "done"
    assert {step["text_source"] for step in second["steps"]} == {"ai"}
    assert visit.paid() == (STEPS, STEPS, 1)
