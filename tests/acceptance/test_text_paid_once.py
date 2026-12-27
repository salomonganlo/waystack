"""The text and resources of a step are paid for once (#261): a change that re-plans the path
while the AI writes, such as the job market check of a first visit, does not get them asked for
again for the new path version. A client that asks meanwhile is told to wait."""

import asyncio
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import timedelta
from typing import Any, cast

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlmodel import Session, col, select

from app.domain.enrichment import ChangeSummary
from app.domain.market import PostSearch
from app.domain.product_needs import ProductNeedsAnswer
from app.models import Developer, PathVersion, Roadmap
from app.roadmaps import Roadmaps
from tests.acceptance.test_ai_call_limits import set_attempts
from tests.acceptance.test_cap_agent import (
    GOOD_RESULTS,
    STEPS,
    enrich,
    resource_sources,
    step_prompts,
    step_texts,
    summary_prompts,
    text_sources,
)
from tests.acceptance.test_cap_gap import add_to_gap, check_market, undo
from tests.acceptance.test_cap_path import (
    DEMAND,
    open_clinic_project,
    open_python_backend,
    path_of,
    refresh_needs,
    search_posts,
    set_target_domain,
)
from tests.acceptance.test_cap_progress import complete, problem
from tests.conftest import (
    FakeChatModel,
    demand_readings,
    found,
    timeout_error,
    use_chat_models,
    use_market_search,
    use_resource_search,
)


@dataclass
class SearchWhile:
    """A resource search that answers after `meanwhile` ran, once, in other requests."""

    meanwhile: Callable[[], object] = lambda: None
    queries: list[str] = field(default_factory=list[str])

    async def __call__(self, query: str) -> object:
        self.queries.append(query)
        if len(self.queries) == 1:
            await asyncio.to_thread(self.meanwhile)
        return found(GOOD_RESULTS)


@dataclass
class Visit:
    """A roadmap, whose AI and search calls are counted."""

    client: TestClient
    roadmap: str
    model: FakeChatModel
    search: SearchWhile
    told: list[tuple[int, str]] = field(default_factory=list[tuple[int, str]])

    def while_writing(self, change: Callable[[], object]) -> None:
        """Make `change` while the AI writes. The text of the path as it is then is asked
        for at once, as a client that does not know better would."""

        def change_and_ask() -> None:
            change()
            self.ask_too_early()

        self.search.meanwhile = change_and_ask

    def ask_too_early(self) -> None:
        path_of(self.client, self.roadmap)
        self.told.append(problem(self.client.post(f"{self.roadmap}/path/enrichment")))

    def write(self) -> dict[str, Any]:
        return enrich(self.client, self.roadmap)

    def order(self) -> None:
        """What a goal asks for on a first visit: its market check, or its product needs."""
        if self.client.get(self.roadmap).json()["priority_source"] == "market demand":
            check_market(self.client, self.roadmap)
        else:
            refresh_needs(self.client, self.roadmap)

    def paid(self) -> tuple[int, int, int]:
        """The calls made: step texts, resource searches, summaries."""
        return (
            len(step_prompts(self.model)),
            len(self.search.queries),
            len(summary_prompts(self.model)),
        )


def visiting(client: TestClient, roadmap: str) -> Visit:
    search_posts(client)
    model = FakeChatModel(
        answers=[
            ChangeSummary(summary="Demand moved your steps."),
            ProductNeedsAnswer(needs=["Docker", "PostgreSQL"]),
        ],
        by_prompt={**step_texts(range(1, STEPS + 2)), **demand_readings(26, DEMAND)},
    )
    search = SearchWhile()
    use_chat_models(client, model)
    use_resource_search(client, search)  # pyright: ignore[reportArgumentType]
    return Visit(client, roadmap, model, search)


@pytest.fixture
def role(client: TestClient) -> Visit:
    return visiting(client, open_python_backend(client))


@pytest.fixture
def project(client: TestClient) -> Visit:
    return visiting(client, open_clinic_project(client))


WAIT = (409, "enrichment-running")


def assert_all_written(path: dict[str, Any], version: int) -> None:
    assert (path["version"], path["enrichment"]) == (version, "done")
    assert (text_sources(path), resource_sources(path)) == ({"ai"}, {"ai"})


# --- A first visit: the text and the order are asked for together ----------------------------


@pytest.mark.parametrize("goal", ["role", "project"])
def test_an_order_that_arrives_while_the_ai_writes_pays_for_no_step_twice(
    request: pytest.FixtureRequest, goal: str
) -> None:
    visit: Visit = request.getfixturevalue(goal)
    steps = len(path_of(visit.client, visit.roadmap)["steps"])
    visit.while_writing(visit.order)

    first = visit.write()

    assert visit.told == [WAIT]
    assert (first["version"], first["enrichment"]) == (2, "open")  # what is current now
    assert_all_written(visit.write(), 2)
    assert visit.paid() == (steps, steps, 1)


@pytest.mark.parametrize("goal", ["role", "project"])
def test_an_order_that_arrives_after_the_text_pays_for_the_summary_alone(
    request: pytest.FixtureRequest, goal: str
) -> None:
    visit: Visit = request.getfixturevalue(goal)
    steps = len(path_of(visit.client, visit.roadmap)["steps"])
    visit.write()

    visit.order()

    assert_all_written(visit.write(), 2)
    assert visit.paid() == (steps, steps, 1)


# --- The text never waits for the order, so nothing that happens to it can stop the text -----


async def failing_search(_: PostSearch) -> object:
    raise timeout_error()


@pytest.mark.parametrize("search", [failing_search, None], ids=["fails", "no key"])
def test_the_text_is_written_once_whatever_becomes_of_the_market_check(
    role: Visit, search: Callable[[PostSearch], object] | None
) -> None:
    use_market_search(role.client, search)  # pyright: ignore[reportArgumentType]
    role.while_writing(role.order)

    assert_all_written(role.write(), 1)

    assert role.told == [WAIT]
    assert role.paid() == (STEPS, STEPS, 0)


# --- What else can change the path while the AI writes ----------------------------------------


def test_a_gap_change_while_the_ai_writes_pays_for_the_new_step_alone(role: Visit) -> None:
    role.while_writing(lambda: add_to_gap(role.client, role.roadmap, "Elixir"))

    role.write()

    assert_all_written(role.write(), 2)
    assert role.paid() == (STEPS + 1, STEPS + 1, 1)


def test_a_completed_step_while_the_ai_writes_pays_for_no_step_twice(role: Visit) -> None:
    role.while_writing(lambda: complete(role.client, role.roadmap, 1))

    role.write()

    assert_all_written(role.write(), 2)
    assert role.paid() == (STEPS, STEPS, 1)


def test_of_two_re_plans_while_the_ai_writes_only_the_last_is_enriched(role: Visit) -> None:
    def two_changes() -> None:
        role.order()
        role.ask_too_early()
        add_to_gap(role.client, role.roadmap, "Elixir")

    role.while_writing(two_changes)

    role.write()

    assert role.told == [WAIT, WAIT]
    assert_all_written(role.write(), 3)
    assert role.paid() == (STEPS + 1, STEPS + 1, 1)


def test_a_version_that_has_a_later_one_gets_no_paid_attempt(role: Visit) -> None:
    """A request can read the current version just before a re-plan makes the next one."""
    path_of(role.client, role.roadmap)
    role.order()
    app = cast(FastAPI, role.client.app)
    with Session(app.state.engine) as session:
        first, second = session.exec(select(PathVersion).order_by(col(PathVersion.number))).all()
        developer = session.get_one(
            Developer, session.get_one(Roadmap, first.roadmap_id).developer_id
        )
        roadmaps = Roadmaps(session, app.state.skill_graph, developer)

        assert roadmaps.claim_enrichment(first) is None
        assert roadmaps.claim_enrichment(second) == 1


def test_a_new_target_domain_while_the_ai_writes_pays_for_no_step_twice(role: Visit) -> None:
    def aim_elsewhere() -> None:
        set_target_domain(role.client, role.roadmap, "healthtech")
        role.order()

    role.while_writing(aim_elsewhere)

    role.write()

    assert_all_written(role.write(), 2)
    assert role.paid() == (STEPS, STEPS, 1)


def test_what_the_earlier_version_could_not_get_is_asked_for_again(role: Visit) -> None:
    role.model.error = timeout_error()
    role.while_writing(role.order)
    role.write()
    role.model.error = None

    assert_all_written(role.write(), 2)

    assert len(role.search.queries) == STEPS  # these had succeeded the first time


def test_a_version_whose_earlier_request_died_starts_after_its_claim(role: Visit) -> None:
    set_attempts(role.client, 1, claimed_for=timedelta(minutes=1))
    role.order()

    role.ask_too_early()
    running = path_of(role.client, role.roadmap)

    assert role.told == [WAIT]
    assert (running["version"], running["enrichment"]) == (2, "running")
    assert role.paid() == (0, 0, 0)

    set_attempts(role.client, 0, claimed_for=timedelta(seconds=-1))
    assert_all_written(role.write(), 2)


def test_a_refusal_whose_reason_has_just_ended_only_asks_to_wait(
    role: Visit, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The other request ends between this one's refused claim and its look at the state."""
    claim, refused = Roadmaps.claim_enrichment, [True]

    def refused_once(
        roadmaps: Roadmaps, version: PathVersion, *, counted: bool = True
    ) -> int | None:
        return None if refused and refused.pop() else claim(roadmaps, version, counted=counted)

    monkeypatch.setattr(Roadmaps, "claim_enrichment", refused_once)

    role.ask_too_early()

    assert role.told == [WAIT]
    assert_all_written(role.write(), 1)


# --- What is carried over ----------------------------------------------------------------------


def test_links_not_searched_without_a_key_are_searched_when_the_skill_comes_back(
    role: Visit,
) -> None:
    use_resource_search(role.client, None)
    add_to_gap(role.client, role.roadmap, "Elixir")
    path_of(role.client, role.roadmap)
    role.write()
    undo(role.client, role.roadmap, "Elixir")
    path_of(role.client, role.roadmap)
    role.write()
    use_resource_search(role.client, role.search)  # pyright: ignore[reportArgumentType]

    add_to_gap(role.client, role.roadmap, "Elixir")
    path_of(role.client, role.roadmap)
    role.write()

    (query,) = role.search.queries
    assert query.startswith("Elixir")
