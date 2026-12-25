"""Where the budget meets the requests that wait for each other (#261, D57, D58): a new path
version waits for the text of the one before it, a second market check for the first one."""

import threading
from collections import Counter
from collections.abc import Callable, Iterator
from concurrent.futures import Future, ThreadPoolExecutor
from datetime import UTC, datetime
from decimal import Decimal
from html import unescape
from typing import cast
from uuid import uuid4

import pytest
from fastapi import FastAPI
from sqlmodel import Session

from app.domain.budget import REQUEST_LIMITS, TOO_MANY_REQUESTS, CallStatus
from app.models import LedgerEntry, PathVersion
from tests.acceptance.test_ai_budget import USED_UP, Budgeted, Start
from tests.acceptance.test_ai_budget import start as start
from tests.acceptance.test_api_roadmaps import make_roadmap, problem_type
from tests.acceptance.test_cap_agent import NOTICE, RETRY, STEPS, enrich, notice, text_sources
from tests.acceptance.test_cap_gap import add_to_gap
from tests.acceptance.test_cap_path import open_python_backend, path_version
from tests.acceptance.test_cap_profile import HTMX
from tests.acceptance.test_text_paid_once import asks_by_itself
from tests.acceptance.test_text_paid_once import pool as pool

A_PART = "0.01"  # an allowance for some calls of a path, not for all of them
AMPLE = "100"
SOON = 0.3  # for a request to arrive, and to find that it has to wait


@pytest.fixture(autouse=True)
def look_again_at_once(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("app.api.enrichment.CHECK_AGAIN_SECONDS", 0.01)
    monkeypatch.setattr("app.running_checks.CHECK_AGAIN_SECONDS", 0.01)


def spend(app: Budgeted, dollars: str, *, requests: int = 1) -> None:
    """Calls of other requests of the developer, `dollars` each, made just now."""
    with Session(cast(FastAPI, app.client.app).state.engine) as session:
        for _ in range(requests):
            session.add(
                LedgerEntry(
                    id=uuid4(),
                    developer_id=1,
                    request_id=uuid4(),
                    kind="review",
                    provider="anthropic",
                    model="test-model",
                    status=CallStatus.ANSWERED,
                    reserved=Decimal(dollars),
                    cost=Decimal(dollars),
                    reserved_at=datetime.now(UTC),
                )
            )
        session.commit()


def once(do: Callable[[], object]) -> Callable[[str], object]:
    """`do`, during the first search only."""
    left = [do]
    return lambda _: left.pop()() if left else None


def kinds(app: Budgeted) -> Counter[str]:
    return Counter(entry.kind for entry in app.rows(LedgerEntry))


def attempts(app: Budgeted) -> dict[int, int]:
    return {version.number: version.enrichment_attempts for version in app.rows(PathVersion)}


def assert_no_claim_is_left(app: Budgeted) -> None:
    assert {version.enrichment_claimed_until for version in app.rows(PathVersion)} == {None}


# --- A path version that waits, and a budget that runs out ------------------------------------


def test_a_waiting_version_the_budget_refuses_says_so_once_and_keeps_its_attempt(
    start: Start, pool: ThreadPoolExecutor
) -> None:
    app = start(ai_allowance_day_usd=A_PART)
    path = open_python_backend(app.client)
    page = app.client.get(path).text
    waiting: list[Future[str]] = []

    def add_a_skill_and_use_up_the_day() -> None:
        changed = add_to_gap(app.client, path, "Elixir").text
        assert asks_by_itself(changed)
        waiting.append(pool.submit(lambda: enrich(app.client, changed).text))
        threading.Event().wait(SOON)
        assert not waiting[0].done()
        spend(app, "1")

    app.while_searching = once(add_a_skill_and_use_up_the_day)

    first = enrich(app.client, page).text
    paid = kinds(app)
    second = waiting[0].result(timeout=10)

    assert 0 < paid["find_resources"] + paid["write_step_text"] < 2 * STEPS
    assert kinds(app) == paid  # version 2 reserved nothing
    assert path_version(second) == "2"
    assert NOTICE in notice(second) and USED_UP in unescape(notice(second))
    assert RETRY in second and not asks_by_itself(second)
    again = enrich(app.client, app.client.get(path).text).text  # a new visit asks once
    assert not asks_by_itself(again) and kinds(app) == paid
    assert attempts(app) == {1: 1, 2: 0}  # version 1 paid for a part
    assert_no_claim_is_left(app)
    assert path_version(first) == "2"


def test_an_api_client_that_was_told_to_wait_is_refused_with_the_reason(start: Start) -> None:
    app = start(ai_allowance_day_usd=A_PART)
    url = make_roadmap(app.client)
    app.client.get(f"{url}/path")
    told: list[str] = []

    def add_a_skill_and_ask() -> None:
        add_to_gap(app.client, url.removeprefix("/api/v1"), "Elixir")
        told.append(problem_type(app.client.post(f"{url}/path/enrichment")))
        spend(app, "1")

    app.while_searching = once(add_a_skill_and_ask)
    app.client.post(f"{url}/path/enrichment")

    answer = app.client.post(f"{url}/path/enrichment").json()

    assert told == ["enrichment-running"]
    assert (answer["version"], answer["enrichment"]) == (2, "open")
    assert USED_UP in answer["ai_unavailable"]["reason"]
    assert attempts(app) == {1: 1, 2: 0}


def test_text_taken_over_from_an_earlier_version_is_not_in_the_ledger_again(
    start: Start, pool: ThreadPoolExecutor
) -> None:
    app = start(ai_allowance_day_usd=AMPLE)
    path = open_python_backend(app.client)
    page = app.client.get(path).text
    waiting: list[Future[str]] = []

    def add_a_skill() -> None:
        changed = add_to_gap(app.client, path, "Elixir").text
        waiting.append(pool.submit(lambda: enrich(app.client, changed).text))
        threading.Event().wait(SOON)

    app.while_searching = once(add_a_skill)
    enrich(app.client, page)

    assert text_sources(waiting[0].result(timeout=10)) == {"ai"}
    assert kinds(app) == {
        "write_step_text": STEPS + 1,
        "find_resources": STEPS + 1,
        "summarize_changes": 1,
    }


# --- A waiting market check and a waiting text on one page ------------------------------------


class Gates:
    """Holds the market search and the resource searches until each is let go."""

    def __init__(self) -> None:
        self.reached = {"posts": threading.Event(), "resources": threading.Event()}
        self.open = {"posts": threading.Event(), "resources": threading.Event()}

    def __call__(self, kind: str) -> None:
        self.reached[kind].set()
        assert self.open[kind].wait(20)


@pytest.fixture
def gates() -> Iterator[Gates]:
    gates = Gates()
    yield gates
    for gate in gates.open.values():
        gate.set()  # a failed test leaves no request behind


@pytest.mark.parametrize("ends_first", ["posts", "resources"])
def test_a_waiting_check_and_a_waiting_text_end_in_either_order(
    start: Start, pool: ThreadPoolExecutor, gates: Gates, ends_first: str
) -> None:
    app = start(ai_allowance_day_usd=AMPLE)
    app.while_searching = gates
    path = open_python_backend(app.client)
    page = app.client.get(path).text

    def check() -> str:
        """A market check, and then the text the page asks for when the answer lands on it."""
        answer = app.client.post(f"{path}/market", headers=HTMX).text
        return enrich(app.client, answer).text if asks_by_itself(answer) else answer

    writing = pool.submit(lambda: enrich(app.client, page).text)
    assert gates.reached["resources"].wait(10)
    changed = add_to_gap(app.client, path, "Elixir").text
    waiting_text = pool.submit(lambda: enrich(app.client, changed).text)
    checking = pool.submit(check)
    assert gates.reached["posts"].wait(10)
    waiting_check = pool.submit(check)
    threading.Event().wait(SOON)
    assert not waiting_text.done() and not waiting_check.done()

    second = "resources" if ends_first == "posts" else "posts"
    gates.open[ends_first].set()
    if ends_first == "resources":
        assert text_sources(waiting_text.result(timeout=10)) == {"ai"}
    threading.Event().wait(SOON)
    gates.open[second].set()

    answers = [f.result(timeout=20) for f in (writing, waiting_text, checking, waiting_check)]
    assert all(NOTICE not in answer for answer in answers)
    last = app.client.get(path).text
    assert text_sources(last) == {"ai"} and not asks_by_itself(last)
    paid = kinds(app)
    assert (paid["write_step_text"], paid["find_resources"]) == (STEPS + 1, STEPS + 1)
    assert paid["search_posts"] == 3  # one check
    assert_no_claim_is_left(app)


# --- Requests a minute ------------------------------------------------------------------------


MOST_REQUESTS = next(limit.most for limit in REQUEST_LIMITS if limit.kind is None)


def test_a_request_that_waits_and_pays_nothing_is_not_one_of_the_ten_a_minute(
    start: Start, pool: ThreadPoolExecutor
) -> None:
    """The ledger counts requests that paid for a call: a second tab costs nothing."""
    app = start(ai_allowance_day_usd=AMPLE)
    url = make_roadmap(app.client)
    spend(app, "0.001", requests=MOST_REQUESTS - 1)
    tabs: list[Future[dict[str, object]]] = []

    def check() -> dict[str, object]:
        return app.client.post(f"{url}/market").json()

    def two_more_tabs() -> None:
        tabs.extend(pool.submit(check) for _ in range(2))
        threading.Event().wait(SOON)

    app.while_searching = once(two_more_tabs)

    tenth = check()

    assert tenth["ai_unavailable"] is None
    assert [tab.result(timeout=10) for tab in tabs] == [tenth, tenth]
    # The next one that has to pay is the eleventh.
    assert check()["ai_unavailable"] == {"reason": TOO_MANY_REQUESTS}
