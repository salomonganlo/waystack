"""JSON API, follow-up questions and free-text goals (#259), through the HTTP seam."""

from collections.abc import Callable
from datetime import date
from typing import Any, cast

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import Field
from sqlalchemy.exc import IntegrityError

from app.config import ModelChoice
from app.domain.follow_ups import FollowUpQuestions, QuestionKind, SuggestedQuestion
from app.domain.goal_interpretation import GoalInterpretation, SuggestedTarget
from app.roadmaps import Roadmaps
from tests.acceptance.test_api_roadmaps import (
    PYTHON_BACKEND,
    ROADMAPS,
    make_roadmap,
    problem_type,
    skill_ids,
)
from tests.acceptance.test_cap_gap import FASTAPI
from tests.acceptance.test_cap_profile import choose_developer, create_developer
from tests.conftest import (
    CsrfTestClient,
    FakeChatModel,
    auth_error,
    malformed_output,
    server_error,
    timeout_error,
    use_chat_models,
)
from tests.databases import write_at_once

QUESTIONS_URL = "/api/v1/goal-questions"
FREE_TEXT = f"{ROADMAPS}/free-text"
CLINIC = {"goal": "A booking app with a  FastAPI backend", "goal_type": "project"}
QUESTIONS = FollowUpQuestions(
    questions=[
        SuggestedQuestion(
            text="Which kind of service?",
            kind=QuestionKind.SINGLE_CHOICE,
            options=["Public API", "Internal worker"],
        ),
        SuggestedQuestion(text="Which database do you use today?", kind=QuestionKind.SHORT_TEXT),
    ]
)
INTERPRETATION = GoalInterpretation(
    targets=[
        SuggestedTarget(skill_id=FASTAPI, level="Intermediate", priority=1),
        SuggestedTarget(custom_skill="Rust", level="Beginner", priority=2),
    ]
)
ANTHROPIC = ModelChoice(provider="anthropic", model="claude-haiku-5-5")
OPENAI = ModelChoice(provider="openai", model="gpt-x")
AI_ERRORS = [timeout_error, server_error, auth_error, malformed_output]


class WritesMeanwhile(FakeChatModel):
    """Answers after another connection has written, and notes the connections held then."""

    app: Any = None
    held: list[int] = Field(default_factory=list[int])

    def with_structured_output(self, schema: Any, **kwargs: Any) -> Any:
        engine = self.app.state.engine
        write_at_once(engine)  # fails with "database is locked" if a write is open
        self.held.append(engine.pool.checkedout())
        return super().with_structured_output(schema, **kwargs)


def test_a_goal_gets_its_follow_up_questions(client: TestClient) -> None:
    create_developer(client)
    model = FakeChatModel(answer=QUESTIONS)
    use_chat_models(client, model)

    asked = client.post(QUESTIONS_URL, json=CLINIC)

    assert asked.status_code == 200, asked.text
    assert asked.json() == {
        "questions": [
            {
                "text": "Which kind of service?",
                "kind": "single choice",
                "options": ["Public API", "Internal worker"],
            },
            {"text": "Which database do you use today?", "kind": "short text", "options": []},
        ],
        "asks_purpose": False,
        "existing_roadmap_id": None,
        "ai_unavailable": None,
        "model_switch": None,
    }
    assert "A booking app with a FastAPI backend" in "\n".join(model.received)
    assert client.get(ROADMAPS).json() == []


def test_a_template_gets_questions_until_it_has_a_roadmap(client: TestClient) -> None:
    url = make_roadmap(client)
    model = FakeChatModel(answer=QUESTIONS)
    use_chat_models(client, model)

    new = client.post(QUESTIONS_URL, json={"template_id": "ai-engineer"}).json()
    asked = len(model.received)
    known = client.post(QUESTIONS_URL, json=PYTHON_BACKEND).json()

    assert (len(new["questions"]), new["existing_roadmap_id"]) == (2, None)
    assert (known["questions"], f"{ROADMAPS}/{known['existing_roadmap_id']}") == ([], url)
    assert len(model.received) == asked  # nothing asked for a roadmap that only reopens


def test_only_a_new_stack_asks_what_it_is_for(client: TestClient) -> None:
    create_developer(client)

    new_stack = client.post(QUESTIONS_URL, json={"goal": "Move to Go", "goal_type": "new stack"})

    assert new_stack.json()["asks_purpose"] is True


@pytest.mark.parametrize("error", AI_ERRORS)
def test_when_the_ai_fails_there_are_no_questions_and_the_answer_says_so(
    client: TestClient, error: Callable[[], Exception]
) -> None:
    create_developer(client)
    use_chat_models(client, FakeChatModel(error=error()))

    asked = client.post(QUESTIONS_URL, json=CLINIC)

    assert (asked.status_code, asked.json()["questions"]) == (200, [])
    assert asked.json()["ai_unavailable"]["reason"]
    assert "raw provider text" not in asked.text


@pytest.mark.parametrize(
    ("body", "location"),
    [
        ({"goal": "  "}, "body.goal"),
        ({"goal": "x" * 301}, "body.goal"),
        ({"goal": "Go", "goal_type": "hobby"}, "body.goal_type"),
        ({"template_id": "unknown"}, "body.template_id"),
        ({}, "body"),
        ({"goal": "Go", **PYTHON_BACKEND}, "body"),
    ],
)
def test_a_refused_goal_is_never_sent_to_the_ai(
    client: TestClient, body: dict[str, str], location: str
) -> None:
    create_developer(client)
    model = FakeChatModel(answer=QUESTIONS)
    use_chat_models(client, model)

    refused = client.post(QUESTIONS_URL, json=body)

    assert (refused.status_code, problem_type(refused)) == (422, "invalid-request")
    assert [error["location"] for error in refused.json()["errors"]] == [location]
    assert model.received == []


def test_a_free_text_goal_becomes_the_active_roadmap_with_its_answers(
    client: TestClient, today: date
) -> None:
    make_roadmap(client)
    model = FakeChatModel(answer=INTERPRETATION)
    use_chat_models(client, model)

    made = client.post(
        FREE_TEXT,
        json={
            **CLINIC,
            "purpose": "job",  # only a new stack has one
            "hours_per_week": 12,
            "target_date": "2027-06-01",
            "target_domain": "HealthTech",
            "follow_ups": [
                {"question": "Which kind of service?", "answer": " Public  API "},
                {"question": "Which database?", "answer": " "},
            ],
        },
    )

    assert made.status_code == 201, made.text
    roadmap = made.json()
    assert (roadmap.pop("ai_unavailable"), roadmap.pop("model_switch")) == (None, None)
    assert client.get(made.headers["location"]).json() == roadmap
    assert (roadmap["goal"], roadmap["goal_type"]) == (
        "A booking app with a FastAPI backend",
        "project",
    )
    assert (roadmap["goal_source"], roadmap["is_active"]) == ("ai", True)
    assert (roadmap["purpose"], roadmap["priority_source"]) == (None, "product needs")
    assert (roadmap["hours_per_week"], roadmap["target_domain"]) == (12, "healthtech")
    assert roadmap["follow_ups"] == [{"question": "Which kind of service?", "answer": "Public API"}]
    assert "Public API" in "\n".join(model.received)
    gap = client.get(f"{made.headers['location']}/gap").json()
    assert {FASTAPI, "Rust"} <= set(skill_ids(gap["items"]))


def test_a_new_stack_to_build_something_keeps_its_purpose(client: TestClient) -> None:
    create_developer(client)
    use_chat_models(client, FakeChatModel(answer=INTERPRETATION))

    made = client.post(
        FREE_TEXT, json={"goal": "Learn Rust", "goal_type": "new stack", "purpose": "build"}
    ).json()

    assert (made["purpose"], made["priority_source"]) == ("build", "product needs")


@pytest.mark.parametrize("error", AI_ERRORS)
def test_when_the_ai_fails_the_closest_template_is_used_and_the_answer_says_so(
    client: TestClient, error: Callable[[], Exception]
) -> None:
    create_developer(client)
    use_chat_models(client, FakeChatModel(error=error()))

    made = client.post(FREE_TEXT, json={"goal": "Build a python api"})

    assert made.status_code == 201
    assert made.json()["goal_source"] == "fallback"
    assert made.json()["ai_unavailable"]["reason"]
    assert "raw provider text" not in made.text


def test_a_goal_no_template_matches_asks_for_one_and_makes_nothing(client: TestClient) -> None:
    create_developer(client)  # no chat model is configured

    refused = client.post(FREE_TEXT, json={"goal": "Knit a jumper"})

    assert (refused.status_code, problem_type(refused)) == (422, "goal-template-needed")
    assert "no AI provider is configured" in refused.json()["detail"]
    assert client.get(ROADMAPS).json() == []


def test_a_goal_that_clashes_with_a_concurrent_change_is_a_conflict_and_makes_nothing(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    create_developer(client)
    use_chat_models(client, FakeChatModel(answer=INTERPRETATION))

    def clash(*args: object) -> None:
        raise IntegrityError("insert", {}, Exception("clash"))

    monkeypatch.setattr(Roadmaps, "activate", clash)

    refused = client.post(FREE_TEXT, json=CLINIC)

    assert (refused.status_code, problem_type(refused)) == (409, "roadmaps-changed")
    assert client.get(ROADMAPS).json() == []


@pytest.mark.parametrize(
    ("answers", "location"),
    [
        ({"goal": ""}, "body.goal"),
        ({"hours_per_week": 0}, "body.hours_per_week"),
        ({"target_date": "2026-12-07"}, "body.target_date"),
        ({"target_domain": "x" * 41}, "body.target_domain"),
        ({"purpose": "fun"}, "body.purpose"),
        ({"follow_ups": [{"question": "q", "answer": "a"}] * 4}, "body.follow_ups"),
        ({"follow_ups": [{"question": "q", "answer": "a" * 201}]}, "body.follow_ups.0.answer"),
    ],
)
def test_a_refused_answer_is_never_sent_to_the_ai(
    client: TestClient, today: date, answers: dict[str, object], location: str
) -> None:
    create_developer(client)
    model = FakeChatModel(answer=INTERPRETATION)
    use_chat_models(client, model)

    refused = client.post(FREE_TEXT, json={**CLINIC, **answers})

    assert (refused.status_code, problem_type(refused)) == (422, "invalid-request")
    assert [error["location"] for error in refused.json()["errors"]] == [location]
    assert model.received == []
    assert client.get(ROADMAPS).json() == []


def test_a_template_roadmap_keeps_its_follow_up_answers(client: TestClient) -> None:
    follow_ups = [{"question": "Which kind of service?", "answer": "Payments"}]

    url = make_roadmap(client, follow_ups=follow_ups)

    assert client.get(url).json()["follow_ups"] == follow_ups


def test_an_answer_by_another_model_than_the_preferred_one_says_so(client: TestClient) -> None:
    create_developer(client)
    use_chat_models(
        client,
        FakeChatModel(answers=[QUESTIONS, INTERPRETATION]),
        FakeChatModel(error=server_error()),
        choices=(ANTHROPIC, OPENAI),
    )
    before = client.post(QUESTIONS_URL, json=CLINIC).json()
    client.put("/api/v1/profile/preferred-model", json={"preferred_model": OPENAI.name})

    answers = [client.post(url, json=CLINIC).json() for url in (QUESTIONS_URL, FREE_TEXT)]

    assert before["model_switch"] is None
    for answer in answers:
        assert answer["ai_unavailable"] is None
        switch = answer["model_switch"]
        assert switch["first"] == {"name": "openai:gpt-x", "label": "OpenAI · gpt-x"}
        assert switch["answered_by"]["name"] == ANTHROPIC.name
        assert switch["message"].startswith("Your chosen model (OpenAI · gpt-x) was unavailable")


@pytest.mark.parametrize("url", [QUESTIONS_URL, FREE_TEXT])
def test_no_connection_or_write_is_held_while_the_ai_answers(
    client: CsrfTestClient, url: str
) -> None:
    create_developer(client)
    model = WritesMeanwhile(answers=[QUESTIONS, INTERPRETATION], app=cast(FastAPI, client.app))
    use_chat_models(client, model)

    answer = client.post(url, json=CLINIC)

    assert answer.json()["ai_unavailable"] is None, answer.text
    assert set(model.held) == {0}


def test_questions_and_goals_use_only_the_callers_own_data(client: TestClient) -> None:
    url = make_roadmap(client)  # Ada knows Python; her template has a roadmap
    create_developer(client, "Grace Example", "grace@example.com")
    model = FakeChatModel(answers=[QUESTIONS, INTERPRETATION])
    use_chat_models(client, model)

    asked = client.post(QUESTIONS_URL, json=PYTHON_BACKEND).json()
    own = client.post(FREE_TEXT, json=CLINIC).headers["location"]

    assert asked["existing_roadmap_id"] is None
    assert "Python: Advanced" not in "\n".join(model.received)
    assert [f"{ROADMAPS}/{r['id']}" for r in client.get(ROADMAPS).json()] == [own]
    choose_developer(client)
    assert client.get(url).json()["is_active"] is True
