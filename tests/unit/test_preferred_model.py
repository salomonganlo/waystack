"""The preferred model (#89): `ChatModels.preferring` and the model switch notice."""

import asyncio

import pytest
from langchain_core.prompts import ChatPromptTemplate
from pydantic import BaseModel

from app.config import ModelChoice
from app.llm.factory import ChatModels
from app.llm.failures import TIMED_OUT, AIResult, ModelSwitch, model_switch_notice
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


def test_an_answer_after_the_first_model_failed_records_a_model_switch() -> None:
    failing = FakeChatModel(error=timeout_error())
    answering = FakeChatModel(answer=Greeting(text="hi"))
    chat_models = ChatModels((failing, answering), choices=(ANTHROPIC, OPENAI))

    ask(chat_models)

    assert chat_models.switches == [ModelSwitch(ANTHROPIC, TIMED_OUT, OPENAI)]


def test_no_switch_when_the_first_model_answers_or_none_does() -> None:
    answering = FakeChatModel(answer=Greeting(text="hi"))
    failing = FakeChatModel(error=timeout_error())
    first_answers = ChatModels((answering, failing), choices=(ANTHROPIC, OPENAI))
    all_fail = ChatModels((failing, failing), choices=(ANTHROPIC, OPENAI))

    ask(first_answers)
    ask(all_fail)

    assert first_answers.switches == []
    assert all_fail.switches == []


def test_unnamed_models_keep_their_order_and_each_request_gets_its_own_switches() -> None:
    chat_models = ChatModels((FakeChatModel(), FakeChatModel()))

    request_models = chat_models.preferring("openai:gpt-x")

    assert request_models.models == chat_models.models
    assert request_models.switches is not chat_models.switches
