"""The limits on what one roadmap can make the app pay for (#223): the steps of a path,
the enrichment attempts of a path version, and one enrichment of a version at a time."""

import re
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
    AUTO_ENRICHMENT,
    ENRICHMENT_URL,
    GOOD_RESULTS,
    NOTICE,
    RETRY,
    STEPS,
    ReviewWhileAnotherWriteLands,
    enrich,
    notice,
    other_session,
    step_prompts,
    step_texts,
    text_sources,
)
from tests.acceptance.test_cap_gap import DOCKER, add_to_gap, refusal_in, rows, undo_url
from tests.acceptance.test_cap_path import (
    open_clinic_project,
    open_python_backend,
    path_version,
    rank_needs,
)
from tests.acceptance.test_cap_profile import HTMX, create_developer
from tests.conftest import (
    CsrfTestClient,
    FakeChatModel,
    FakeGitHub,
    FakeMarketSearch,
    FakeSearch,
    found,
    job_post_results,
    opening_tags,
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


# --- The steps of a path -----------------------------------------------------------------


def test_a_custom_skill_past_the_path_limit_is_refused_with_a_message_and_not_stored(
    limited: LimitedClient,
) -> None:
    client = limited(max_path_steps=STEPS + 1)
    roadmap = open_python_backend(client)
    assert add_to_gap(client, roadmap, "Elixir").status_code == 200  # the last one that fits

    response = add_to_gap(client, roadmap, "Gleam")

    assert response.status_code == 422
    assert f"past its limit of {STEPS + 1} steps" in response.text
    page = client.get(roadmap).text
    assert "Gleam" not in rows(page, "data-gap-item")
    assert set(rows(page, "data-adjustment")) == {"Elixir"}
    assert len(rows(page, "data-step")) == STEPS + 1


def suggestion_fields(page: str, marker: str, name: str) -> tuple[str, dict[str, str]]:
    """The opening tag of the suggestion of `name`, and the fields its form posts."""
    (row,) = [tag for tag in opening_tags(page, marker) if f'data-name="{name}"' in tag]
    form = page[page.index(row) : page.index("</form>", page.index(row))]
    fields = dict(re.findall(r'<input type="hidden" name="([^"]+)" value="([^"]*)"', form))
    return row, fields


@pytest.mark.parametrize("panel", ["market", "product-needs"])
def test_a_suggestion_past_the_path_limit_is_refused_once_in_its_own_row(
    limited: LimitedClient, panel: str
) -> None:
    client = limited(max_path_steps=STEPS)
    if panel == "market":
        roadmap, marker = open_python_backend(client), "data-market-suggestion"
        posts = job_post_results(26, {"Docker": 21, "Redis": 16, "Kubernetes": 6})
        use_market_search(client, FakeMarketSearch(posts))
    else:
        roadmap, marker = open_clinic_project(client), "data-needs-suggestion"
        rank_needs(client, "Docker", "Redis", "Kubernetes")  # Docker is a target
    client.post(f"{roadmap}/{panel}", headers=HTMX)
    row, fields = suggestion_fields(client.get(roadmap).text, marker, "Kubernetes")

    response = client.post(f"{roadmap}/additions", data=fields, headers=HTMX)

    assert response.status_code == 422
    alert = refusal_in(response.text, row, "</li>")
    assert alert.startswith(f"This would take the path past its limit of {STEPS} steps.")
    assert "Kubernetes" not in rows(client.get(roadmap).text, "data-gap-item")


def test_a_refused_suggestion_that_is_no_longer_offered_says_why_under_the_gap_form(
    limited: LimitedClient,
) -> None:
    client = limited(max_path_steps=STEPS)
    roadmap = open_python_backend(client)
    stale = {"name": "Redis", "level": "Beginner", "from_suggestion": "true"}

    response = client.post(f"{roadmap}/additions", data=stale, headers=HTMX)

    assert "past its limit" in refusal_in(response.text, "data-add-form", 'id="path"')


def test_at_the_limit_a_change_that_adds_no_step_is_still_accepted(limited: LimitedClient) -> None:
    client = limited(max_path_steps=STEPS + 1)
    roadmap = open_python_backend(client)
    add_to_gap(client, roadmap, "Elixir")

    response = add_to_gap(client, roadmap, "Elixir", "Advanced")

    assert response.status_code == 200
    assert rows(response.text, "data-gap-item")["Elixir"]["target"] == "Advanced"


def test_undoing_an_exclusion_past_the_limit_is_refused_and_the_skill_stays_excluded(
    limited: LimitedClient,
) -> None:
    client = limited(max_path_steps=STEPS)
    roadmap = open_python_backend(client)
    client.post(f"{roadmap}/exclusions", data={"skill_id": DOCKER}, headers=HTMX)
    page = add_to_gap(client, roadmap, "Elixir").text  # takes the freed place

    response = client.post(undo_url(page, "exclude", DOCKER), headers=HTMX)

    assert response.status_code == 422
    assert f"past its limit of {STEPS} steps" in response.text
    assert DOCKER in rows(client.get(roadmap).text, "data-excluded-item")


def test_a_goal_larger_than_the_limit_keeps_all_its_steps_and_takes_no_more(
    limited: LimitedClient,
) -> None:
    client = limited(max_path_steps=2)
    roadmap = open_python_backend(client)

    response = add_to_gap(client, roadmap, "Elixir")

    assert response.status_code == 422
    assert len(rows(client.get(roadmap).text, "data-step")) == STEPS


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


def enrich_version(client: TestClient, roadmap: str, number: int = 1) -> httpx2.Response:
    """Post the enrichment request whatever the page offers, as a script would."""
    return client.post(f"{roadmap}/versions/{number}/enrichment", headers=HTMX)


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


def test_after_the_maximum_attempts_nothing_is_asked_and_the_notice_says_the_text_stays(
    limited: LimitedClient,
) -> None:
    client = limited(max_enrichment_attempts=2)
    roadmap = open_python_backend(client)
    failing(client)
    first = enrich(client, client.get(roadmap).text).text
    assert RETRY in first
    last = enrich(client, first).text
    model, search = working(client)

    response = enrich_version(client, roadmap)

    assert response.status_code == 200
    assert (model.received, search.queries) == ([], [])
    for markup in (last, response.text, client.get(roadmap).text):
        assert RETRY not in markup
        assert ENRICHMENT_URL.search(markup) is None  # nor does the page ask by itself
        assert text_sources(markup) == {"pending"}
        assert NOTICE in notice(markup)
        assert "the AI service timed out" in notice(markup)
        assert "tried 2 times for this path version, so its standard text stays" in notice(markup)


def test_a_re_plan_after_the_maximum_attempts_makes_a_version_the_ai_may_write(
    limited: LimitedClient,
) -> None:
    client = limited(max_enrichment_attempts=1)
    roadmap = open_python_backend(client)
    failing(client)
    enrich(client, client.get(roadmap).text)
    working(client)

    page = client.post(f"{roadmap}/exclusions", data={"skill_id": DOCKER}, headers=HTMX).text
    response = enrich(client, page).text

    assert path_version(response) == "2"
    assert text_sources(response) == {"ai"}


def test_an_attempt_counts_before_its_calls_so_one_that_died_is_counted_too(
    limited: LimitedClient,
) -> None:
    client = limited(max_enrichment_attempts=1)
    roadmap = open_python_backend(client)
    set_attempts(client, 1, claimed_for=timedelta(seconds=-1))
    model, search = working(client)

    response = enrich_version(client, roadmap).text

    assert (model.received, search.queries) == ([], [])
    assert "tried 1 time for this path version" in notice(response)  # with no reason stored


def test_one_attempt_asks_for_no_more_steps_than_the_path_limit(limited: LimitedClient) -> None:
    client = limited(max_path_steps=2)
    roadmap = open_python_backend(client)  # a goal of more steps than that
    model, search = working(client)

    response = enrich(client, client.get(roadmap).text).text

    assert len(step_prompts(model)) == len(search.queries) == 2
    assert text_sources(response) == {"ai", "pending"}
    assert RETRY in response


def test_page_loads_without_any_key_use_up_no_attempt_so_a_key_added_later_enriches(
    limited: LimitedClient,
) -> None:
    client = limited(max_enrichment_attempts=2)
    roadmap = open_python_backend(client)  # no chat model, no Tavily key
    for _ in range(4):
        answer = enrich(client, client.get(roadmap).text).text
        assert "no AI provider is configured" in notice(answer)
        assert RETRY in answer
        assert AUTO_ENRICHMENT.search(answer) is None  # not by itself: that would loop
    model = FakeChatModel(by_prompt=step_texts(range(1, STEPS + 1)))
    use_chat_models(client, model)

    response = enrich(client, client.get(roadmap).text).text

    assert path_version(response) == "1"
    assert len(step_prompts(model)) == STEPS
    assert text_sources(response) == {"ai"}
    assert notice(response) == ""


def test_an_answer_that_redraws_the_path_after_a_try_without_a_key_does_not_ask_again(
    client: TestClient,
) -> None:
    roadmap = open_python_backend(client)
    enrich(client, client.get(roadmap).text)

    response = client.post(f"{roadmap}/runway/confirm", headers=HTMX).text

    assert RETRY in response
    assert AUTO_ENRICHMENT.search(response) is None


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

    response = enrich(client, client.get(roadmap).text).text

    assert "tried 1 time for this path version" in notice(response)
    assert RETRY not in response


# --- One enrichment of a version at a time -------------------------------------------------


def test_a_request_during_another_ones_enrichment_asks_nothing_and_says_so(
    client: TestClient,
) -> None:
    roadmap = open_python_backend(client)
    page = client.get(roadmap).text
    once = threading.Lock()  # each step's call runs it
    meanwhile: list[str] = []

    def a_second_tab_asks() -> None:
        if once.acquire(blocking=False):
            meanwhile.append(enrich_version(client, roadmap).text)
            meanwhile.append(client.get(roadmap).text)

    model = ReviewWhileAnotherWriteLands(
        by_prompt=step_texts(range(1, STEPS + 1)), meanwhile=a_second_tab_asks
    )
    search = FakeSearch(found(GOOD_RESULTS))
    use_chat_models(client, model)
    use_resource_search(client, search)

    response = enrich(client, page).text

    assert len(step_prompts(model)) == len(search.queries) == STEPS  # paid for once
    assert text_sources(response) == {"ai"}
    second_answer, second_page = meanwhile
    assert "data-enrichment-running" in second_answer
    assert RETRY not in second_answer and AUTO_ENRICHMENT.search(second_answer) is None
    assert notice(second_answer) == ""  # nothing failed
    assert AUTO_ENRICHMENT.search(second_page)  # its request learns how the first one went


def test_a_request_during_an_uncounted_attempt_says_so_and_never_answers_with_a_spinner(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Without any key: htmx keeps a tab's trigger, already fired, when an answer brings the
    same one back, so such an answer would leave the tab waiting for good."""
    roadmap = open_python_backend(client)
    page = client.get(roadmap).text
    meanwhile: list[str] = []

    async def while_a_second_tab_asks(
        path: PathBrief, context: EnricherContext
    ) -> AIResult[Enrichment]:
        answer = await run_in_threadpool(enrich_version, client, roadmap)
        meanwhile.append(answer.text)
        return await enrich_path(path, context)

    monkeypatch.setattr("app.api.enrichment.enrich_path", while_a_second_tab_asks)

    first_answer = enrich(client, page).text

    (second_answer,) = meanwhile  # refused at once: it did not run an attempt of its own
    assert "data-enrichment-running" in second_answer and "Check again" in second_answer
    assert AUTO_ENRICHMENT.search(second_answer) is None
    assert RETRY in first_answer and NOTICE in notice(first_answer)


@pytest.mark.parametrize("attempts", [0, 1, 5])
@pytest.mark.parametrize("claimed_for", [None, timedelta(seconds=-1), timedelta(minutes=1)])
def test_an_enrichment_answer_never_leaves_only_a_spinner(
    client: TestClient, attempts: int, claimed_for: timedelta | None
) -> None:
    """Whatever an earlier request left behind, ended, died or running, with or without
    counted attempts, and no key: the answer says why, or offers to ask again."""
    roadmap = open_python_backend(client)
    set_attempts(client, attempts, claimed_for)

    answer = enrich_version(client, roadmap).text

    assert AUTO_ENRICHMENT.search(answer) is None
    assert ENRICHMENT_URL.search(answer) or "data-enrichment-used-up" in answer


def test_the_page_can_say_that_its_enrichment_request_never_got_an_answer(
    client: TestClient,
) -> None:
    """The server died meanwhile: the page's script shows this text in the spinner's place."""
    roadmap = open_python_backend(client)

    page = client.get(roadmap).text

    assert "js/enrichment.js" in page
    (lost,) = re.findall(r"<span data-lost-enrichment hidden>.*?</span>", page, re.S)
    assert f'<a href="{roadmap}"' in lost


def test_an_answer_that_redraws_the_path_during_the_enrichment_keeps_the_pages_own_request(
    client: TestClient,
) -> None:
    roadmap = open_python_backend(client)
    set_attempts(client, 1, claimed_for=timedelta(minutes=1))

    response = client.post(f"{roadmap}/runway/confirm", headers=HTMX).text

    assert AUTO_ENRICHMENT.search(response)  # hx-preserve keeps the element already there
    assert RETRY not in response


def test_the_claim_of_a_request_that_died_expires(client: TestClient) -> None:
    roadmap = open_python_backend(client)
    model, _ = working(client)
    set_attempts(client, 1, claimed_for=timedelta(minutes=1))
    enrich_version(client, roadmap)
    assert model.received == []

    set_attempts(client, 1, claimed_for=timedelta(seconds=-1))
    response = enrich_version(client, roadmap).text

    assert text_sources(response) == {"ai"}


def test_the_json_api_has_the_configured_limits_too(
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
