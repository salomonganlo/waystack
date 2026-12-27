"""JSON API, evidence for a step and its AI review (#259), through the HTTP seam."""

from typing import Any, cast

import httpx2
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.domain.evidence import ReviewAnswer, Verdict
from tests.acceptance.test_api_roadmaps import (
    PYTHON_BACKEND,
    ROADMAPS,
    make_roadmap,
    problem_type,
)
from tests.acceptance.test_cap_agent import ANTHROPIC, IN_TIME, OPENAI, SlowChatModel, timed
from tests.acceptance.test_cap_agent import deadline_client as deadline_client
from tests.acceptance.test_cap_gap import GIT
from tests.acceptance.test_cap_profile import choose_developer, create_developer
from tests.acceptance.test_cap_progress import EVIDENCE, HINT, ReviewWhileAnotherWriteLands
from tests.conftest import (
    FakeChatModel,
    FakeLinkReader,
    auth_error,
    extracted,
    malformed_output,
    server_error,
    timeout_error,
    use_chat_models,
    use_link_reader,
)
from tests.databases import write_at_once

DONE = ReviewAnswer(verdict=Verdict.DONE)
NOT_YET = ReviewAnswer(verdict=Verdict.NOT_YET, hint=HINT)
LINK = "https://example.com/my-repo"


def first_step(client: TestClient, url: str) -> tuple[dict[str, Any], str]:
    """The roadmap's path, and the evidence URL of its next step."""
    path = client.get(f"{url}/path").json()
    return path, f"{url}/steps/{path['next_step_id']}/evidence"


def submit(client: TestClient, url: str, **evidence: object) -> httpx2.Response:
    return client.post(url, json={"text": EVIDENCE, **evidence})


def test_a_done_review_completes_the_step_and_answers_the_new_path(client: TestClient) -> None:
    url = make_roadmap(client)
    _, evidence = first_step(client, url)
    use_chat_models(client, FakeChatModel(answer=DONE))

    response = submit(client, evidence)

    assert response.status_code == 200
    answer = response.json()
    assert (answer["verdict"], answer["hint"], answer["ai_unavailable"]) == ("done", None, None)
    path = answer["path"]
    assert path["version"] == 2
    assert path["steps"][0]["status"] == "done"
    assert path["next_step_id"] == path["steps"][1]["id"]
    assert path == client.get(f"{url}/path").json()


def test_a_not_yet_review_gives_a_hint_and_leaves_the_path(client: TestClient) -> None:
    url = make_roadmap(client)
    path, evidence = first_step(client, url)
    use_chat_models(client, FakeChatModel(answer=NOT_YET))

    answer = submit(client, evidence).json()

    assert (answer["verdict"], answer["hint"]) == ("not_yet", HINT)
    assert answer["path"] == path


def test_the_attempts_are_listed_latest_first_and_follow_the_skill(client: TestClient) -> None:
    url = make_roadmap(client)
    path, evidence = first_step(client, url)
    assert client.get(evidence).json() == []
    use_chat_models(client, FakeChatModel(answer=NOT_YET))
    use_link_reader(client, FakeLinkReader(extracted(LINK, "My repository")))
    submit(client, evidence, link=LINK, ai_use="It explained an error to me.")
    use_chat_models(client, FakeChatModel(answer=DONE))
    new_path = submit(client, evidence).json()["path"]

    attempts = client.get(evidence).json()

    latest, first = attempts
    assert (latest["verdict"], latest["hint"], latest["link"], latest["link_read"]) == (
        "done",
        None,
        None,
        None,
    )
    assert first == {
        "id": first["id"],
        "text": EVIDENCE,
        "link": LINK,
        "link_read": True,
        "ai_use": "It explained an error to me.",
        "verdict": "not_yet",
        "hint": HINT,
        "submitted_at": first["submitted_at"],
    }
    assert first["submitted_at"].endswith("Z")
    same_skill, other_skill = new_path["steps"][:2]
    assert same_skill["id"] != path["next_step_id"]
    assert client.get(f"{url}/steps/{same_skill['id']}/evidence").json() == attempts
    assert client.get(f"{url}/steps/{other_skill['id']}/evidence").json() == []


@pytest.mark.parametrize(
    ("evidence", "locations"),
    [
        ({"text": "Too short."}, ["body.text"]),
        ({"link": "ftp://example.com/repo"}, ["body.link"]),
        ({"ai_use": "x" * 2_001}, ["body.ai_use"]),
        ({"text": "", "link": "not a link"}, ["body.text", "body.link"]),
        ({"text": None}, ["body.text"]),
        ({"links": []}, ["body.links"]),
        ({"text": f"{EVIDENCE}\x00"}, ["body.text"]),  # Postgres stores no NUL
        ({"link": "https://example.com/\x00", "ai_use": "a\x00b"}, ["body.link", "body.ai_use"]),
    ],
)
def test_refused_evidence_names_its_fields_and_is_not_reviewed(
    client: TestClient, evidence: dict[str, object], locations: list[str]
) -> None:
    _, url = first_step(client, make_roadmap(client))
    model = FakeChatModel(answer=DONE)
    use_chat_models(client, model)

    response = submit(client, url, **evidence)

    assert (response.status_code, problem_type(response)) == (422, "invalid-request")
    assert [error["location"] for error in response.json()["errors"]] == locations
    assert model.received == []
    assert client.get(url).json() == []


@pytest.mark.parametrize("nothing", [None, "", "  "])
def test_an_empty_link_and_ai_use_mean_none(client: TestClient, nothing: str | None) -> None:
    _, url = first_step(client, make_roadmap(client))
    use_chat_models(client, FakeChatModel(answer=NOT_YET))

    response = submit(client, url, link=nothing, ai_use=nothing)

    assert response.status_code == 200
    (attempt,) = client.get(url).json()
    assert (attempt["link"], attempt["ai_use"]) == (None, None)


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
def test_a_failed_ai_gives_no_verdict_keeps_the_attempt_and_says_why(
    client: TestClient, error: Exception | None, reason: str
) -> None:
    url = make_roadmap(client)
    path, evidence = first_step(client, url)
    use_chat_models(client, *([FakeChatModel(error=error)] if error else []))

    response = submit(client, evidence)

    assert response.status_code == 200
    answer = response.json()
    assert (answer["verdict"], answer["hint"]) == (None, None)
    assert answer["ai_unavailable"] == {"reason": reason}
    assert answer["path"] == path
    assert [attempt["verdict"] for attempt in client.get(evidence).json()] == [None]
    done = client.post(evidence.replace("/evidence", "/completion"))
    assert done.json()["steps"][0]["status"] == "done_self_reported"


def test_a_review_by_another_model_than_the_preferred_one_says_so(client: TestClient) -> None:
    url = make_roadmap(client)
    _, evidence = first_step(client, url)
    use_chat_models(
        client,
        FakeChatModel(answer=NOT_YET),
        FakeChatModel(error=server_error()),
        choices=(ANTHROPIC, OPENAI),
    )
    before = submit(client, evidence).json()
    client.put("/api/v1/profile/preferred-model", json={"preferred_model": OPENAI.name})

    answer = submit(client, evidence).json()

    assert before["model_switch"] is None
    assert (answer["verdict"], answer["ai_unavailable"]) == ("not_yet", None)
    assert answer["model_switch"]["first"]["name"] == OPENAI.name
    assert answer["model_switch"]["answered_by"]["name"] == ANTHROPIC.name


def test_the_outage_switch_gives_no_verdict_and_asks_no_model(client: TestClient) -> None:
    _, url = first_step(client, make_roadmap(client))
    model = FakeChatModel(answer=DONE)
    use_chat_models(client, model, outage=True)

    answer = submit(client, url).json()

    assert (answer["verdict"], answer["ai_unavailable"]) == (None, {"reason": "AI switched off"})
    assert model.received == []


def test_a_slow_review_is_cut_off_at_the_deadline(deadline_client: TestClient) -> None:
    _, url = first_step(deadline_client, make_roadmap(deadline_client))
    use_chat_models(deadline_client, SlowChatModel(answer=DONE))

    response, took = timed(lambda: submit(deadline_client, url))

    assert took < IN_TIME
    assert response.json()["ai_unavailable"] == {"reason": "the AI service timed out"}


def test_a_step_done_already_or_replaced_is_not_reviewed(client: TestClient) -> None:
    url = make_roadmap(client)
    git, api = client.get(f"{url}/path").json()["steps"][:2]
    client.post(f"{url}/steps/{git['id']}/completion")
    model = FakeChatModel(answer=DONE)
    use_chat_models(client, model)

    done = submit(client, f"{url}/steps/{git['id']}/evidence")
    stale = submit(client, f"{url}/steps/{api['id']}/evidence")

    assert (done.status_code, problem_type(done)) == (409, "step-already-done")
    assert (stale.status_code, problem_type(stale)) == (409, "stale-step")
    assert model.received == []


def test_a_step_replaced_during_its_review_is_a_conflict_and_the_attempt_is_kept(
    client: TestClient,
) -> None:
    url = make_roadmap(client)
    path, evidence = first_step(client, url)
    other = f"{url}/steps/{path['steps'][1]['id']}/completion"
    model = ReviewWhileAnotherWriteLands(answer=DONE, meanwhile=lambda: client.post(other))
    use_chat_models(client, model)

    response = submit(client, evidence)

    assert (response.status_code, problem_type(response)) == (409, "stale-step")
    assert "The attempt is kept" in response.json()["detail"]
    assert [attempt["verdict"] for attempt in client.get(evidence).json()] == ["done"]
    now = client.get(f"{url}/path").json()
    statuses = {step["skill"]["skill_id"]: step["status"] for step in now["steps"]}
    assert (now["version"], statuses[GIT]) == (2, "pending")


def test_no_connection_is_held_during_the_review(client: TestClient) -> None:
    _, url = first_step(client, make_roadmap(client))
    engine = cast(FastAPI, client.app).state.engine
    held: list[int] = []

    def write_meanwhile() -> None:
        write_at_once(engine)
        held.append(engine.pool.checkedout())

    use_chat_models(client, ReviewWhileAnotherWriteLands(answer=DONE, meanwhile=write_meanwhile))

    assert submit(client, url).json()["verdict"] == "done"
    assert held == [0]


def test_another_developers_evidence_is_not_found_and_not_added_to(client: TestClient) -> None:
    url = make_roadmap(client)
    path, evidence = first_step(client, url)
    use_chat_models(client, FakeChatModel(answer=NOT_YET))
    submit(client, evidence)
    kept = client.get(evidence).json()
    sibling = client.post(ROADMAPS, json={"template_id": "ai-engineer"}).headers["location"]
    model = FakeChatModel(answer=DONE)
    use_chat_models(client, model)
    by_sibling = f"{sibling}/steps/{path['next_step_id']}/evidence"
    refused = [client.get(by_sibling), submit(client, by_sibling)]
    create_developer(client, "Grace Example", "grace@example.com")
    own = client.post(ROADMAPS, json=PYTHON_BACKEND).headers["location"]
    by_own = f"{own}/steps/{path['next_step_id']}/evidence"  # theirs, by our roadmap

    refused += [client.get(evidence), submit(client, evidence)]
    refused += [client.get(by_own), submit(client, by_own)]

    for response in refused:
        assert (response.status_code, problem_type(response)) == (404, "not-found")
    assert model.received == []
    choose_developer(client)
    assert client.get(evidence).json() == kept
    assert client.get(f"{url}/path").json() == path
