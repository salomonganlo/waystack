"""JSON API, the AI's additions to a path (#259), through the HTTP seam: every answer of the
route keeps the path, whatever the AI does."""

import threading
from datetime import timedelta
from typing import Any, cast

import httpx2
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.domain.enrichment import ChangeSummary
from tests.acceptance.test_ai_call_limits import (
    LimitedClient,
    failing,
    outage,
    set_attempts,
    working,
)
from tests.acceptance.test_ai_call_limits import limited as limited
from tests.acceptance.test_api_roadmaps import (
    PYTHON_BACKEND,
    ROADMAPS,
    make_roadmap,
    problem_type,
)
from tests.acceptance.test_cap_agent import (
    ANTHROPIC,
    GOOD_RESULTS,
    IN_TIME,
    OPENAI,
    STEPS,
    SlowChatModel,
    run_while_the_ai_answers,
    step_prompts,
    step_texts,
    timed,
)
from tests.acceptance.test_cap_agent import deadline_client as deadline_client
from tests.acceptance.test_cap_profile import choose_developer, create_developer
from tests.conftest import (
    FakeChatModel,
    auth_error,
    malformed_output,
    server_error,
    timeout_error,
    use_chat_models,
)
from tests.databases import write_at_once


def enrich(client: TestClient, url: str) -> httpx2.Response:
    return client.post(f"{url}/path/enrichment")


def sources(path: dict[str, Any], kind: str = "text_source") -> set[str]:
    return {step[kind] for step in path["steps"]}


def test_the_enrichment_answers_with_the_path_the_ai_wrote(client: TestClient) -> None:
    url = make_roadmap(client)
    before = client.get(f"{url}/path").json()
    assert before["enrichment"] == "open"
    working(client)

    response = enrich(client, url)

    assert response.status_code == 200
    path = response.json()
    assert (path["version"], path["enrichment"], path["ai_unavailable"]) == (1, "done", None)
    assert sources(path) == sources(path, "resources_source") == {"ai"}
    assert path["steps"][0]["objective"] == "AI objective 1"
    assert path["steps"][0]["ai_pairing_tip"] == "AI tip 1"
    assert path["steps"][0]["resources"][0]["url"] == GOOD_RESULTS[0][1]
    assert [step["id"] for step in path["steps"]] == [step["id"] for step in before["steps"]]
    assert path.pop("model_switch") is None  # said of the request, not of the path
    assert client.get(f"{url}/path").json() == path


def test_a_path_not_read_yet_is_planned_first(client: TestClient) -> None:
    url = make_roadmap(client)
    working(client)

    path = enrich(client, url).json()

    assert (path["version"], path["enrichment"]) == (1, "done")


def test_the_ai_sums_up_what_a_re_plan_changed(client: TestClient) -> None:
    url = make_roadmap(client)
    first = client.get(f"{url}/path").json()
    assert first["summary"] is None
    client.post(f"{url}/steps/{first['next_step_id']}/completion")
    use_chat_models(
        client,
        FakeChatModel(
            by_prompt=step_texts(range(1, STEPS + 1)), answer=ChangeSummary(summary="Git is done.")
        ),
    )

    assert enrich(client, url).json()["summary"] == "Git is done."
    assert client.get(f"{url}/path/versions/2").json()["summary"] == "Git is done."


def test_a_finished_enrichment_answers_the_path_and_asks_nothing(client: TestClient) -> None:
    url = make_roadmap(client)
    working(client)
    path = enrich(client, url).json()
    model, search = working(client)

    again = enrich(client, url)

    assert (again.status_code, again.json()) == (200, path)
    assert (model.received, search.queries) == ([], [])


@pytest.mark.parametrize(
    ("error", "reason"),
    [
        (timeout_error(), "the AI service timed out"),
        (server_error(), "the AI service failed"),
        (auth_error(), "the AI service refused its key"),
        (malformed_output(), "the AI gave an unusable answer"),
        (None, "no AI provider is configured"),
    ],
)
def test_a_failed_ai_keeps_the_standard_path_and_says_why(
    client: TestClient, error: Exception | None, reason: str
) -> None:
    url = make_roadmap(client)
    before = client.get(f"{url}/path").json()
    use_chat_models(client, *([FakeChatModel(error=error)] if error else []))

    response = enrich(client, url)

    assert response.status_code == 200
    path = response.json()
    assert reason in path["ai_unavailable"]["reason"]
    assert "raw provider text" not in response.text
    texts = [step["objective"] for step in path["steps"]]
    assert texts == [step["objective"] for step in before["steps"]]


def test_the_outage_switch_keeps_the_standard_path_and_asks_no_model(client: TestClient) -> None:
    url = make_roadmap(client)
    outage(client)

    path = enrich(client, url).json()

    assert path["ai_unavailable"]["reason"] == "AI switched off"
    assert (path["enrichment"], len(path["steps"])) == ("open", STEPS)


def test_a_slow_ai_is_cut_off_at_the_deadline(deadline_client: TestClient) -> None:
    url = make_roadmap(deadline_client)
    use_chat_models(deadline_client, SlowChatModel(by_prompt=step_texts(range(1, STEPS + 1))))

    response, took = timed(lambda: enrich(deadline_client, url))

    assert took < IN_TIME
    assert "the AI service timed out" in response.json()["ai_unavailable"]["reason"]


def test_used_up_attempts_are_a_problem_and_the_path_says_so(limited: LimitedClient) -> None:
    client = limited(max_enrichment_attempts=1)
    url = make_roadmap(client)
    failing(client)
    last = enrich(client, url).json()
    model, search = working(client)

    response = enrich(client, url)

    assert last["enrichment"] == "used up"
    assert (response.status_code, problem_type(response)) == (409, "enrichment-used-up")
    assert "AI was tried 1 time for this path version" in response.json()["detail"]
    assert (model.received, search.queries) == ([], [])
    assert {**client.get(f"{url}/path").json(), "model_switch": None} == last


def test_a_path_whose_only_attempt_died_says_that_the_ai_is_unavailable(
    limited: LimitedClient,
) -> None:
    client = limited(max_enrichment_attempts=1)
    url = make_roadmap(client)
    client.get(f"{url}/path")
    set_attempts(client, 1, claimed_for=timedelta(seconds=-1))

    path = client.get(f"{url}/path").json()

    assert (path["enrichment"], path["ai_unavailable"]) == ("used up", {"reason": None})


def test_a_request_during_another_ones_enrichment_is_refused_and_pays_nothing(
    client: TestClient,
) -> None:
    url = make_roadmap(client)
    once = threading.Lock()  # each step's call runs it
    meanwhile: list[httpx2.Response] = []

    def another_client_asks() -> None:
        if once.acquire(blocking=False):
            meanwhile.extend([enrich(client, url), client.get(f"{url}/path")])

    run_while_the_ai_answers(client, another_client_asks)

    response = enrich(client, url)

    refused, read = meanwhile
    assert (refused.status_code, problem_type(refused)) == (409, "enrichment-running")
    assert (read.status_code, read.json()["enrichment"]) == (200, "running")
    assert (response.json()["enrichment"], sources(response.json())) == ("done", {"ai"})


def test_the_developers_preferred_model_is_asked_first(client: TestClient) -> None:
    url = make_roadmap(client)
    first, preferred = (
        FakeChatModel(by_prompt=step_texts(range(1, STEPS + 1), tag=tag)) for tag in ("A", "B")
    )
    use_chat_models(client, first, preferred, choices=(ANTHROPIC, OPENAI))
    client.put("/api/v1/profile/preferred-model", json={"preferred_model": OPENAI.name})

    enrich(client, url)

    assert (len(step_prompts(preferred)), first.received) == (STEPS, [])


def test_text_by_another_model_than_the_preferred_one_says_so(client: TestClient) -> None:
    url = make_roadmap(client)
    use_chat_models(
        client,
        FakeChatModel(by_prompt=step_texts(range(1, STEPS + 1))),
        FakeChatModel(error=server_error()),
        choices=(ANTHROPIC, OPENAI),
    )
    client.put("/api/v1/profile/preferred-model", json={"preferred_model": OPENAI.name})

    path = enrich(client, url).json()

    assert path["ai_unavailable"] is None
    assert path["model_switch"]["first"]["name"] == OPENAI.name
    assert path["model_switch"]["answered_by"]["name"] == ANTHROPIC.name


def test_no_connection_is_held_while_the_ai_writes(client: TestClient) -> None:
    url = make_roadmap(client)
    engine = cast(FastAPI, client.app).state.engine
    held: list[int] = []
    one_at_a_time = threading.Lock()

    def write_meanwhile() -> None:
        with one_at_a_time:
            write_at_once(engine)
            held.append(engine.pool.checkedout())

    run_while_the_ai_answers(client, write_meanwhile)

    path = enrich(client, url).json()

    assert held and set(held) == {0}
    assert path["ai_unavailable"] is None


def test_another_developers_path_cannot_be_enriched(client: TestClient) -> None:
    url = make_roadmap(client)
    path = client.get(f"{url}/path").json()
    create_developer(client, "Grace Example", "grace@example.com")
    client.post(ROADMAPS, json=PYTHON_BACKEND)
    model, search = working(client)

    response = enrich(client, url)

    assert (response.status_code, problem_type(response)) == (404, "not-found")
    assert (model.received, search.queries) == ([], [])
    choose_developer(client)
    assert client.get(f"{url}/path").json() == path
