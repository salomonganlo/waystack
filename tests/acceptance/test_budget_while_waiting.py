"""Where the budget meets requests made at the same time (#261, D57, D58): a client told to wait
for the text of an earlier path version, and a second market check that waits for the first."""

import threading
from collections import Counter
from collections.abc import Callable, Iterator
from concurrent.futures import Future, ThreadPoolExecutor
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any, cast
from uuid import uuid4

import pytest
from fastapi import FastAPI
from sqlmodel import Session

from app.domain.budget import REQUEST_LIMITS, TOO_MANY_REQUESTS, CallStatus
from app.models import LedgerEntry, PathVersion
from tests.acceptance.test_ai_budget import USED_UP, Budgeted, Start
from tests.acceptance.test_ai_budget import start as start
from tests.acceptance.test_cap_agent import STEPS, enrich, reason_of, text_sources
from tests.acceptance.test_cap_gap import add_to_gap, check_market
from tests.acceptance.test_cap_path import open_python_backend, path_of
from tests.acceptance.test_cap_progress import problem

A_PART = "0.01"  # an allowance for some calls of a path, not for all of them
AMPLE = "100"
SOON = 0.3  # for a request to arrive, and to find that it has to wait
WAIT = (409, "enrichment-running")


@pytest.fixture(autouse=True)
def look_again_at_once(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("app.running_checks.CHECK_AGAIN_SECONDS", 0.01)


@pytest.fixture
def pool() -> Iterator[ThreadPoolExecutor]:
    with ThreadPoolExecutor() as pool:
        yield pool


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


def add_a_skill_and_ask(app: Budgeted, path: str) -> tuple[int, str]:
    """Re-plan the path and ask for its text at once; returns the refusal."""
    add_to_gap(app.client, path, "Elixir")
    path_of(app.client, path)
    return problem(app.client.post(f"{path}/path/enrichment"))


# --- A path version whose client waits, and a budget that runs out ----------------------------


def test_a_version_the_budget_refuses_says_so_and_keeps_its_attempt(start: Start) -> None:
    app = start(ai_allowance_day_usd=A_PART)
    path = open_python_backend(app.client)
    told: list[tuple[int, str]] = []

    def ask_and_use_up_the_day() -> None:
        told.append(add_a_skill_and_ask(app, path))
        spend(app, "1")

    app.while_searching = once(ask_and_use_up_the_day)

    first = enrich(app.client, path)
    paid = kinds(app)
    second = enrich(app.client, path)

    assert told == [WAIT]
    assert 0 < paid["find_resources"] + paid["write_step_text"] < 2 * STEPS
    assert kinds(app) == paid  # version 2 reserved nothing
    assert (first["version"], second["version"], second["enrichment"]) == (2, 2, "open")
    assert USED_UP in str(reason_of(second))
    assert attempts(app) == {1: 1, 2: 0}  # version 1 paid for a part
    assert_no_claim_is_left(app)


def test_text_taken_over_from_an_earlier_version_is_not_in_the_ledger_again(start: Start) -> None:
    app = start(ai_allowance_day_usd=AMPLE)
    path = open_python_backend(app.client)
    app.while_searching = once(lambda: add_a_skill_and_ask(app, path))
    enrich(app.client, path)

    assert text_sources(enrich(app.client, path)) == {"ai"}
    assert kinds(app) == {
        "write_step_text": STEPS + 1,
        "find_resources": STEPS + 1,
        "summarize_changes": 1,
    }


# --- A market check and a text at the same time -----------------------------------------------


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
def test_a_check_and_a_text_end_in_either_order(
    start: Start, pool: ThreadPoolExecutor, gates: Gates, ends_first: str
) -> None:
    app = start(ai_allowance_day_usd=AMPLE)
    app.while_searching = gates
    path = open_python_backend(app.client)

    writing = pool.submit(enrich, app.client, path)
    assert gates.reached["resources"].wait(10)
    assert add_a_skill_and_ask(app, path) == WAIT
    checking = pool.submit(check_market, app.client, path)
    assert gates.reached["posts"].wait(10)
    waiting_check = pool.submit(check_market, app.client, path)
    threading.Event().wait(SOON)
    assert not waiting_check.done()

    ended = {"posts": checking, "resources": writing}
    gates.open[ends_first].set()
    ended.pop(ends_first).result(timeout=10)
    (second,) = ended
    gates.open[second].set()

    answers = [f.result(timeout=20) for f in (writing, checking, waiting_check)]
    assert [reason_of(answer) for answer in answers] == [None, None, None]
    last = enrich(app.client, path)
    assert text_sources(last) == {"ai"} and last["enrichment"] == "done"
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
    path = open_python_backend(app.client)
    spend(app, "0.001", requests=MOST_REQUESTS - 1)
    tabs: list[Future[dict[str, Any]]] = []

    def two_more_tabs() -> None:
        tabs.extend(pool.submit(check_market, app.client, path) for _ in range(2))
        threading.Event().wait(SOON)

    app.while_searching = once(two_more_tabs)

    tenth = check_market(app.client, path)

    assert tenth["ai_unavailable"] is None
    assert [tab.result(timeout=10) for tab in tabs] == [tenth, tenth]
    # The next one that has to pay is the eleventh.
    assert reason_of(check_market(app.client, path)) == TOO_MANY_REQUESTS
