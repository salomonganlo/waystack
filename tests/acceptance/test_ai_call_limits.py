"""The limits on what one roadmap can make the app pay for (#223): the steps of a path,
the enrichment attempts of a path version, and one enrichment of a version at a time."""

import threading
from collections.abc import Callable, Iterator
from datetime import UTC, datetime, timedelta

import httpx2
import pytest
from fastapi.concurrency import run_in_threadpool
from fastapi.testclient import TestClient
from sqlalchemy import update

from app.agent.path_enrichment import EnricherContext, Enrichment, PathBrief, enrich_path
from app.config import Settings
from app.domain.limits import Limits
from app.llm.failures import AIResult
from app.main import create_app
from app.models import PathVersion
from app.roadmaps import Roadmaps
from app.web import get_github_client
from tests.acceptance.test_cap_agent import (
    GOOD_RESULTS,
    STEPS,
    ReviewWhileAnotherWriteLands,
    enrich,
    other_session,
    reason_of,
    step_prompts,
    step_texts,
    text_sources,
)
from tests.acceptance.test_cap_gap import DOCKER, add_to_gap, by_skill, exclude, gap_of
from tests.acceptance.test_cap_path import open_python_backend, path_of
from tests.acceptance.test_cap_profile import create_developer
from tests.acceptance.test_cap_progress import problem
from tests.conftest import (
    CsrfTestClient,
    FakeChatModel,
    FakeGitHub,
    FakeSearch,
    found,
    timeout_error,
    use_chat_models,
    use_link_reader,
    use_market_search,
    use_resource_search,
)

type LimitedClient = Callable[..., TestClient]


@pytest.fixture
def limited(settings: Settings, fake_github: FakeGitHub) -> Iterator[LimitedClient]:
    """Start the app with other limits, set as the environment sets them."""
    started: list[CsrfTestClient] = []

    def start(**limits: int) -> TestClient:
        app = create_app(settings.model_copy(update=limits))
        app.dependency_overrides[get_github_client] = lambda: fake_github
        client = CsrfTestClient(app)
        client.__enter__()
        started.append(client)
        use_chat_models(client)
        use_link_reader(client, None)
        use_resource_search(client, None)
        use_market_search(client, None)
        return client

    yield start
    for client in started:
        client.__exit__(None, None, None)


# --- The steps of a path: a change past the limit is in `test_api_gap_changes.py` -----------


def test_at_the_limit_a_change_that_adds_no_step_is_still_accepted(limited: LimitedClient) -> None:
    client = limited(max_path_steps=STEPS + 1)
    roadmap = open_python_backend(client)
    assert add_to_gap(client, roadmap, "Elixir").status_code == 200  # the last one that fits

    response = add_to_gap(client, roadmap, "Elixir", "Advanced")

    assert response.status_code == 200
    assert by_skill(response.json()["items"])["Elixir"]["target_level"] == "Advanced"


def test_a_goal_larger_than_the_limit_keeps_all_its_steps_and_takes_no_more(
    limited: LimitedClient,
) -> None:
    client = limited(max_path_steps=2)
    roadmap = open_python_backend(client)

    assert problem(add_to_gap(client, roadmap, "Elixir")) == (409, "too-many-steps")

    assert "Elixir" not in by_skill(gap_of(client, roadmap)["items"])
    assert len(path_of(client, roadmap)["steps"]) == STEPS


# --- The enrichment attempts of a path version ---------------------------------------------


def failing(client: TestClient) -> tuple[FakeChatModel, FakeSearch]:
    """A model and a search that fail for now, and count what they are asked."""
    model, search = FakeChatModel(error=timeout_error()), FakeSearch(error=TimeoutError())
    use_chat_models(client, model)
    use_resource_search(client, search)
    return model, search


def working(client: TestClient) -> tuple[FakeChatModel, FakeSearch]:
    """A model and a search that answer, and count what they are asked."""
    model = FakeChatModel(by_prompt=step_texts(range(1, STEPS + 1)))
    search = FakeSearch(found(GOOD_RESULTS))
    use_chat_models(client, model)
    use_resource_search(client, search)
    return model, search


def ask(client: TestClient, roadmap: str) -> httpx2.Response:
    """Ask for the AI's additions, whatever the answer is."""
    return client.post(f"{roadmap}/path/enrichment")


def set_attempts(client: TestClient, attempts: int, claimed_for: timedelta | None = None) -> None:
    """Leave every path version as requests that started `attempts` attempts would, the
    last one still holding its claim for `claimed_for` (negative: it died before that)."""
    now = datetime.now(UTC)
    with other_session(client) as other:
        other.exec(
            update(PathVersion).values(
                enrichment_attempts=attempts,
                enrichment_claimed_until=None if claimed_for is None else now + claimed_for,
            )
        )
        other.commit()


def test_after_the_maximum_attempts_nothing_is_asked_and_the_standard_text_stays(
    limited: LimitedClient,
) -> None:
    client = limited(max_enrichment_attempts=2)
    roadmap = open_python_backend(client)
    failing(client)
    first, last = enrich(client, roadmap), enrich(client, roadmap)
    model, search = working(client)

    refused = ask(client, roadmap)

    assert (first["enrichment"], last["enrichment"]) == ("open", "used up")
    assert problem(refused) == (409, "enrichment-used-up")
    assert "tried 2 times for this path version" in refused.json()["detail"]
    assert (model.received, search.queries) == ([], [])
    for path in (last, path_of(client, roadmap)):
        assert text_sources(path) == {"pending"}
        assert "the AI service timed out" in str(reason_of(path))


def test_a_re_plan_after_the_maximum_attempts_makes_a_version_the_ai_may_write(
    limited: LimitedClient,
) -> None:
    client = limited(max_enrichment_attempts=1)
    roadmap = open_python_backend(client)
    failing(client)
    enrich(client, roadmap)
    working(client)

    exclude(client, roadmap, DOCKER)
    path_of(client, roadmap)
    path = enrich(client, roadmap)

    assert (path["version"], text_sources(path)) == (2, {"ai"})


def test_an_attempt_counts_before_its_calls_so_one_that_died_is_counted_too(
    limited: LimitedClient,
) -> None:
    client = limited(max_enrichment_attempts=1)
    roadmap = open_python_backend(client)
    set_attempts(client, 1, claimed_for=timedelta(seconds=-1))
    model, search = working(client)

    refused = ask(client, roadmap)

    assert problem(refused) == (409, "enrichment-used-up")
    assert "tried 1 time for this path version" in refused.json()["detail"]
    assert (model.received, search.queries) == ([], [])


def test_one_attempt_asks_for_no_more_steps_than_the_path_limit(limited: LimitedClient) -> None:
    client = limited(max_path_steps=2)
    roadmap = open_python_backend(client)  # a goal of more steps than that
    model, search = working(client)

    path = enrich(client, roadmap)

    assert len(step_prompts(model)) == len(search.queries) == 2
    assert (text_sources(path), path["enrichment"]) == ({"ai", "pending"}, "open")


def test_requests_without_any_key_use_up_no_attempt_so_a_key_added_later_enriches(
    limited: LimitedClient,
) -> None:
    client = limited(max_enrichment_attempts=2)
    roadmap = open_python_backend(client)  # no chat model, no Tavily key
    for _ in range(4):
        path = enrich(client, roadmap)
        assert reason_of(path) == "no AI provider is configured"
        assert path["enrichment"] == "open"
    model = FakeChatModel(by_prompt=step_texts(range(1, STEPS + 1)))
    use_chat_models(client, model)

    path = enrich(client, roadmap)

    assert len(step_prompts(model)) == STEPS
    assert (path["version"], text_sources(path)) == (1, {"ai"})
    assert path["ai_unavailable"] is None


def outage(client: TestClient) -> None:
    use_chat_models(client, outage=True)


def search_key_only(client: TestClient) -> None:
    use_resource_search(client, FakeSearch(found(GOOD_RESULTS)))


@pytest.mark.parametrize("set_up", [failing, outage, search_key_only])
def test_a_failing_provider_the_outage_switch_and_a_search_key_alone_use_up_attempts(
    limited: LimitedClient, set_up: Callable[[TestClient], object]
) -> None:
    client = limited(max_enrichment_attempts=1)
    roadmap = open_python_backend(client)
    set_up(client)

    assert enrich(client, roadmap)["enrichment"] == "used up"


# --- One enrichment of a version at a time -------------------------------------------------


def test_a_request_during_another_ones_enrichment_pays_for_nothing(client: TestClient) -> None:
    roadmap = open_python_backend(client)
    once = threading.Lock()  # each step's call runs it
    meanwhile: list[httpx2.Response] = []

    def a_second_tab_asks() -> None:
        if once.acquire(blocking=False):
            meanwhile.append(ask(client, roadmap))

    model = ReviewWhileAnotherWriteLands(
        by_prompt=step_texts(range(1, STEPS + 1)), meanwhile=a_second_tab_asks
    )
    search = FakeSearch(found(GOOD_RESULTS))
    use_chat_models(client, model)
    use_resource_search(client, search)

    path = enrich(client, roadmap)

    assert len(step_prompts(model)) == len(search.queries) == STEPS  # paid for once
    assert text_sources(path) == {"ai"}
    assert [problem(answer) for answer in meanwhile] == [(409, "enrichment-running")]


def test_a_request_during_an_uncounted_attempt_is_refused_too(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Without any key nothing is paid for, and still only one request runs."""
    roadmap = open_python_backend(client)
    meanwhile: list[httpx2.Response] = []

    async def while_a_second_tab_asks(
        path: PathBrief, context: EnricherContext
    ) -> AIResult[Enrichment]:
        meanwhile.append(await run_in_threadpool(ask, client, roadmap))
        return await enrich_path(path, context)

    monkeypatch.setattr("app.api.v1.enrichment.enrich_path", while_a_second_tab_asks)

    path = enrich(client, roadmap)

    assert [problem(answer) for answer in meanwhile] == [(409, "enrichment-running")]
    assert (path["enrichment"], reason_of(path)) == ("open", "no AI provider is configured")


@pytest.mark.parametrize("attempts", [0, 1, 5])
@pytest.mark.parametrize("claimed_for", [None, timedelta(seconds=-1), timedelta(minutes=1)])
def test_an_enrichment_answer_always_says_what_to_do_next(
    client: TestClient, attempts: int, claimed_for: timedelta | None
) -> None:
    """Whatever an earlier request left behind, ended, died or running, with or without
    counted attempts, and no key."""
    roadmap = open_python_backend(client)
    set_attempts(client, attempts, claimed_for)

    answer = ask(client, roadmap)

    if claimed_for is not None and claimed_for > timedelta(0):
        assert problem(answer) == (409, "enrichment-running")  # wait
    elif attempts == 5:
        assert problem(answer) == (409, "enrichment-used-up")  # give up
    else:
        assert (answer.status_code, answer.json()["enrichment"]) == (200, "open")  # ask again


def test_the_claim_of_a_request_that_died_expires(client: TestClient) -> None:
    roadmap = open_python_backend(client)
    model, _ = working(client)
    set_attempts(client, 1, claimed_for=timedelta(minutes=1))
    assert problem(ask(client, roadmap)) == (409, "enrichment-running")
    assert model.received == []

    set_attempts(client, 1, claimed_for=timedelta(seconds=-1))

    assert text_sources(enrich(client, roadmap)) == {"ai"}


def test_the_requests_have_the_configured_limits(
    monkeypatch: pytest.MonkeyPatch, limited: LimitedClient
) -> None:
    client = limited(max_path_steps=7, max_enrichment_attempts=2)
    create_developer(client)
    seen: list[Limits] = []
    find = Roadmaps.find
    monkeypatch.setattr(
        Roadmaps, "find", lambda self, id_: (seen.append(self.limits), find(self, id_))[1]
    )

    client.get("/api/v1/roadmaps/1")

    assert [(limits.path_steps, limits.enrichment_attempts) for limits in seen] == [(7, 2)]
