"""The preferred model (#89): `ChatModels.preferring` and the model switch notice."""

import asyncio
from dataclasses import fields

import pytest
from langchain_core.prompts import ChatPromptTemplate
from pydantic import BaseModel

from app.config import ModelChoice
from app.llm.factory import ChatModels
from app.llm.failures import TIMED_OUT, AIResult, ModelSwitch, model_switch_notice
from app.llm.switches import recorded_switches, switch_scope
from tests.conftest import FakeChatModel, timeout_error

ANTHROPIC = ModelChoice(provider="anthropic", model="claude-haiku-5-5")
OPENAI = ModelChoice(provider="openai", model="gpt-x")
OLLAMA = ModelChoice(provider="ollama", model="llama3.1:8b")


def configured() -> ChatModels:
    models = tuple(FakeChatModel() for _ in range(3))
    return ChatModels(models, choices=(ANTHROPIC, OPENAI, OLLAMA))


def test_the_preferred_model_goes_first_and_the_rest_keep_their_configured_order() -> None:
    chat_models = configured()

    preferred = chat_models.preferring("ollama:llama3.1:8b")

    assert preferred.choices == (OLLAMA, ANTHROPIC, OPENAI)
    assert preferred.models == (
        chat_models.models[2],
        chat_models.models[0],
        chat_models.models[1],
    )


@pytest.mark.parametrize("choice", [None, "", "openai:gone", "garbage"])
def test_no_choice_or_a_stale_one_keeps_the_default_order(choice: str | None) -> None:
    chat_models = configured()

    assert chat_models.preferring(choice).choices == chat_models.choices


def test_the_model_switch_notice_names_both_models_and_the_safe_reason() -> None:
    switch = ModelSwitch(first=ANTHROPIC, reason=TIMED_OUT, answered_by=OPENAI)

    assert model_switch_notice(switch) == (
        "Your chosen model (Anthropic · claude-haiku-5-5) was unavailable"
        " (the AI service timed out), so OpenAI · gpt-x answered."
    )


class Greeting(BaseModel):
    text: str


def ask(models: ChatModels) -> AIResult[str]:
    prompt = ChatPromptTemplate.from_messages([("human", "Greet")])
    return asyncio.run(
        models.ask("greet", prompt, Greeting, {}, validate=lambda g: g.text, fallback="fixed")
    )


def switching() -> ChatModels:
    failing = FakeChatModel(error=timeout_error())
    answering = FakeChatModel(answer=Greeting(text="hi"))
    return ChatModels((failing, answering), choices=(ANTHROPIC, OPENAI))


def test_an_answer_after_the_first_model_failed_records_a_model_switch() -> None:
    with switch_scope():
        ask(switching())

        assert recorded_switches() == [ModelSwitch(ANTHROPIC, TIMED_OUT, OPENAI)]


def test_no_switch_when_the_first_model_answers_or_none_does() -> None:
    answering = FakeChatModel(answer=Greeting(text="hi"))
    failing = FakeChatModel(error=timeout_error())
    first_answers = ChatModels((answering, failing), choices=(ANTHROPIC, OPENAI))
    all_fail = ChatModels((failing, failing), choices=(ANTHROPIC, OPENAI))

    with switch_scope():
        ask(first_answers)
        ask(all_fail)

        assert recorded_switches() == []


def test_a_call_outside_any_request_scope_leaves_no_switch_for_a_later_scope() -> None:
    ask(switching())  # the app-level models, not a request's copy, outside a request

    with switch_scope():
        assert recorded_switches() == []


def test_each_request_scope_starts_empty_and_concurrent_scopes_do_not_share() -> None:
    async def request(models: ChatModels, pause: float) -> list[ModelSwitch]:
        prompt = ChatPromptTemplate.from_messages([("human", "Greet")])
        with switch_scope():
            await asyncio.sleep(pause)
            await models.ask("greet", prompt, Greeting, {}, validate=lambda g: g.text, fallback="")
            await asyncio.sleep(pause)
            return recorded_switches()

    async def both() -> list[list[ModelSwitch]]:
        answering = ChatModels((FakeChatModel(answer=Greeting(text="hi")),))
        return list(await asyncio.gather(request(switching(), 0.02), request(answering, 0.01)))

    [switched, plain] = asyncio.run(both())

    assert switched == [ModelSwitch(ANTHROPIC, TIMED_OUT, OPENAI)]
    assert plain == []


def test_chat_models_hold_no_per_request_state() -> None:
    assert "switches" not in {field.name for field in fields(ChatModels)}


def test_unnamed_models_keep_their_order() -> None:
    chat_models = ChatModels((FakeChatModel(), FakeChatModel()))

    assert chat_models.preferring("openai:gpt-x").models == chat_models.models
