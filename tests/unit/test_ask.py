"""`ChatModels.ask`: the one AI call module. Tested at its interface with fake chat models
and a recording callback: the result, the outcome recorded for the trace, and the log."""

import asyncio
import dataclasses
import logging
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from langchain_core.callbacks import BaseCallbackHandler
from langchain_core.prompts import ChatPromptTemplate
from pydantic import BaseModel

from app.agent.evidence_review import (
    Checkpoint,
    EvidenceReview,
    ReviewerContext,
    review_evidence,
)
from app.agent.graph import PlannerContext
from app.agent.path_enrichment import (
    EnricherContext,
    Enrichment,
    PathBrief,
    StepBrief,
    enrich_path,
)
from app.config import ModelChoice
from app.domain.follow_ups import InvalidFollowUps
from app.domain.profile import GoalType, LearningFormat, Level
from app.llm.factory import ChatModels
from app.llm.failures import (
    FAILED,
    NOT_CONFIGURED,
    REFUSED_KEY,
    SWITCHED_OFF,
    TIMED_OUT,
    UNUSABLE_ANSWER,
    AIFailure,
    AIResult,
    SkippedModel,
)
from tests.conftest import (
    FakeChatModel,
    FakeLinkReader,
    FakeSearch,
    auth_error,
    extracted,
    found,
    malformed_output,
    server_error,
    timeout_error,
)

NODE = "greet"
PROMPT = ChatPromptTemplate.from_messages([("human", "Greet {name}")])


class Greeting(BaseModel):
    text: str


class Outcomes(BaseCallbackHandler):
    """Records the metadata of every run the call starts, by run name."""

    def __init__(self) -> None:
        self.metadata: dict[str, dict[str, Any]] = {}

    def on_chain_start(self, serialized: Any, inputs: Any, **kwargs: Any) -> None:
        self.metadata[kwargs.get("name", "")] = kwargs.get("metadata") or {}


def shout(answer: Greeting) -> str:
    return answer.text.upper()


def ask(
    models: ChatModels, validate: Callable[[Greeting], str] = shout, fallback: str = "fixed"
) -> AIResult[str]:
    return asyncio.run(
        models.ask(NODE, PROMPT, Greeting, {"name": "Ada"}, validate=validate, fallback=fallback)
    )


def test_an_answer_is_validated_and_recorded_as_ai() -> None:
    outcomes = Outcomes()
    models = ChatModels((FakeChatModel(answer=Greeting(text="hi")),), (outcomes,))

    result = ask(models)

    assert result == AIResult("HI", None)
    assert result.ai_available
    assert result.reason is None
    assert outcomes.metadata[f"{NODE}.outcome"]["outcome"] == "ai"


def reject(answer: Greeting) -> str:
    raise InvalidFollowUps("raw answer text: " + answer.text)


GOOD = Greeting(text="hi")
# (models, outage, validate, the reason, whether it is kept for good, the class logged)
FAILURES = {
    "outage": ((FakeChatModel(answer=GOOD),), True, shout, SWITCHED_OFF, False, "AIOutage"),
    "no model": ((), False, shout, NOT_CONFIGURED, False, "NoChatModel"),
    "timeout": (
        (FakeChatModel(error=timeout_error()),),
        False,
        shout,
        TIMED_OUT,
        False,
        "APITimeoutError",
    ),
    "http 500": (
        (FakeChatModel(error=server_error()),),
        False,
        shout,
        FAILED,
        False,
        "InternalServerError",
    ),
    "http 401": (
        (FakeChatModel(error=auth_error()),),
        False,
        shout,
        REFUSED_KEY,
        False,
        "AuthenticationError",
    ),
    "malformed answer": (
        (FakeChatModel(error=malformed_output()),),
        False,
        shout,
        UNUSABLE_ANSWER,
        True,
        "OutputParserException",
    ),
    "failed validation": (
        (FakeChatModel(answer=GOOD),),
        False,
        reject,
        UNUSABLE_ANSWER,
        True,
        "InvalidFollowUps",
    ),
    "text the database cannot store": (
        (FakeChatModel(answer=Greeting(text="hello\x00 Ada")),),
        False,
        shout,
        UNUSABLE_ANSWER,
        True,
        "UnstorableAnswer",
    ),
    "half a character": (
        (FakeChatModel(answer=Greeting(text="hello \ud800")),),
        False,
        shout,
        UNUSABLE_ANSWER,
        True,
        "UnstorableAnswer",
    ),
    "no tool call": (
        (FakeChatModel(no_answer=True),),
        False,
        shout,
        UNUSABLE_ANSWER,
        False,
        "NoStructuredAnswer",
    ),
}


@pytest.mark.parametrize("case", FAILURES)
def test_a_failure_gives_the_fallback_its_reason_and_an_outcome_and_logs_only_the_class(
    case: str, caplog: pytest.LogCaptureFixture
) -> None:
    models, outage, validate, reason, final, logged_class = FAILURES[case]
    outcomes = Outcomes()
    caplog.set_level(logging.INFO)

    result = ask(ChatModels(models, (outcomes,), outage=outage), validate)

    assert (result.value, result.failure) == ("fixed", AIFailure(reason, final))
    assert not result.ai_available
    metadata = outcomes.metadata[f"{NODE}.outcome"]
    assert (metadata["outcome"], metadata["failure_reason"]) == ("fallback", reason)
    assert logged_class in caplog.text
    assert "raw" not in caplog.text
    assert "test-secret" not in caplog.text


FIRST = ModelChoice(provider="anthropic", model="first-model")
SECOND = ModelChoice(provider="openai", model="second-model")
THIRD = ModelChoice(provider="google_genai", model="third-model")


def test_the_walk_names_the_model_that_answered_and_those_it_skipped_with_their_reasons() -> None:
    models = ChatModels(
        (
            FakeChatModel(error=timeout_error()),
            FakeChatModel(no_answer=True),
            FakeChatModel(answer=GOOD),
        ),
        choices=(FIRST, SECOND, THIRD),
    )

    result = ask(models)

    assert result == AIResult(
        "HI",
        None,
        answered_by=THIRD,
        skipped=(SkippedModel(FIRST, TIMED_OUT), SkippedModel(SECOND, UNUSABLE_ANSWER)),
    )


def test_a_later_model_is_not_asked_once_one_has_answered() -> None:
    later = FakeChatModel(answer=Greeting(text="later"))

    result = ask(ChatModels((FakeChatModel(answer=GOOD), later), choices=(FIRST, SECOND)))

    assert (result.value, result.answered_by, result.skipped) == ("HI", FIRST, ())
    assert later.received == []


def test_when_every_model_fails_the_first_failure_is_the_reason() -> None:
    models = ChatModels(
        (FakeChatModel(error=timeout_error()), FakeChatModel(error=auth_error())),
        choices=(FIRST, SECOND),
    )

    result = ask(models)

    assert result.failure == AIFailure(TIMED_OUT, False)
    assert result.skipped == (SkippedModel(FIRST, TIMED_OUT), SkippedModel(SECOND, REFUSED_KEY))


def test_a_failed_validation_is_not_tried_on_the_next_model() -> None:
    next_model = FakeChatModel(answer=GOOD)

    result = ask(
        ChatModels((FakeChatModel(answer=GOOD), next_model), choices=(FIRST, SECOND)), reject
    )

    assert result.failure == AIFailure(UNUSABLE_ANSWER, True)
    assert next_model.received == []


def test_models_without_a_name_are_skipped_unnamed() -> None:
    result = ask(ChatModels((FakeChatModel(error=timeout_error()), FakeChatModel(answer=GOOD))))

    assert result == AIResult("HI", None, skipped=(SkippedModel(None, TIMED_OUT),))


# --- The one outage switch is `ChatModels.outage`: the Tavily paths read it too ---

LINK = "https://example.com/my-work"


def review_with(models: ChatModels, reader: FakeLinkReader) -> AIResult[EvidenceReview]:
    checkpoint = Checkpoint(skill="Python", task="Write a script", target_level=Level.BEGINNER)
    context = ReviewerContext(chat_models=models, read_link=reader)
    return asyncio.run(review_evidence(checkpoint, "my evidence", LINK, context))


def test_the_outage_switch_stops_the_link_read() -> None:
    reader = FakeLinkReader(extracted(LINK, "a page"))

    result = review_with(ChatModels((), outage=True), reader)

    assert reader.urls == []
    assert result.value.link_read is False


def test_without_the_outage_switch_the_link_is_read() -> None:
    reader = FakeLinkReader(extracted(LINK, "a page"))

    result = review_with(ChatModels(()), reader)

    assert reader.urls == [LINK]
    assert result.value.link_read is True


def enrich_with(models: ChatModels, search: FakeSearch) -> AIResult[Enrichment]:
    step = StepBrief(step_id=1, skill="Python", current_level=None, target_level=Level.BEGINNER)
    path = PathBrief(
        goal_text="a goal",
        goal_type=GoalType.PROJECT,
        preferred_format=LearningFormat.READING,
        to_search=(step,),
    )
    return asyncio.run(enrich_path(path, EnricherContext(chat_models=models, search=search)))


def test_the_outage_switch_does_not_stop_the_resource_search() -> None:
    search = FakeSearch(found([("A guide", "https://docs.example.com/guide")]))

    result = enrich_with(ChatModels((), outage=True), search)

    assert len(search.queries) == 1
    assert result.reason is None
    assert result.value.resources[1][0].url == "https://docs.example.com/guide"


def test_without_the_outage_switch_the_resources_are_searched() -> None:
    search = FakeSearch(found([("A guide", "https://docs.example.com/guide")]))

    result = enrich_with(ChatModels(()), search)

    assert len(search.queries) == 1
    assert result.value.resources[1][0].url == "https://docs.example.com/guide"


def test_no_tavily_key_keeps_the_fallback_links_for_good() -> None:
    step = StepBrief(step_id=1, skill="Python", current_level=None, target_level=Level.BEGINNER)
    path = PathBrief("a goal", GoalType.PROJECT, LearningFormat.READING, to_search=(step,))

    result = asyncio.run(enrich_path(path, EnricherContext(chat_models=ChatModels(()))))

    assert result.value.no_resources == frozenset({1})


# --- The failure handling lives in `ask` alone ---


def test_no_agent_node_handles_ai_failures_itself() -> None:
    sources = {path: path.read_text() for path in Path("app/agent").glob("*.py")}

    leaks = [
        (path.name, pattern)
        for path, source in sources.items()
        for pattern in ("raise AIOutage", "failure_reason(", "record_outcome(", "ai_outage")
        if pattern in source
    ]

    assert leaks == []


@pytest.mark.parametrize("context", [PlannerContext, ReviewerContext, EnricherContext])
def test_no_context_has_its_own_outage_switch(context: type) -> None:
    assert "ai_outage" not in {field.name for field in dataclasses.fields(context)}
