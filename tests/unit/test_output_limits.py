"""Output limits: each holds the longest answer its call accepts, and reaches every provider."""

import re
from pathlib import Path
from typing import Any

import pytest
from langchain_core.messages import HumanMessage
from pydantic import BaseModel, SecretStr

from app.config import LLMProvider, ModelChoice
from app.domain.enrichment import MAX_STEP_TEXT, MAX_SUMMARY, ChangeSummary, StepText
from app.domain.evidence import MAX_HINT, ReviewAnswer, Verdict
from app.domain.follow_ups import (
    MAX_OPTIONS,
    MAX_QUESTION_LENGTH,
    MAX_QUESTIONS,
    FollowUpQuestions,
    QuestionKind,
    SuggestedQuestion,
)
from app.domain.goal_interpretation import MAX_TARGETS, GoalInterpretation, SuggestedTarget
from app.domain.limits import DEFAULT_MAX_PATH_STEPS
from app.domain.market import (
    MAX_CANDIDATE_LENGTH,
    MAX_POST_SKILLS,
    PostSkill,
    PostSkills,
    Requirement,
)
from app.domain.product_needs import ProductNeedsAnswer
from app.domain.profile import MAX_CUSTOM_NAME
from app.llm.factory import build_chat_models
from app.llm.output_limits import (
    OUTPUT_LIMITS,
    THINKING_ROOM,
    output_limit,
    with_output_limit,
)
from app.llm.paid_calls import LogMeter
from tests.conftest import isolated_settings

HAIKU = ModelChoice(provider="anthropic", model="claude-haiku-5-5")
# 1M tokens hold about 2.5M characters with the default model's tokenizer:
# https://platform.claude.com/docs/en/models/haiku-5-5/overview, read on 2026-12-25.
CHARACTERS_PER_TOKEN = 2.5
MARGIN = 1.1

LONGEST_ANSWERS: dict[str, BaseModel] = {
    "ask_follow_ups": FollowUpQuestions(
        questions=[
            SuggestedQuestion(
                text="q" * MAX_QUESTION_LENGTH,
                kind=next(iter(QuestionKind)),
                options=["o" * MAX_QUESTION_LENGTH] * MAX_OPTIONS,
            )
        ]
        * MAX_QUESTIONS
    ),
    "interpret_goal": GoalInterpretation(
        targets=[
            SuggestedTarget(custom_skill="s" * MAX_CUSTOM_NAME, level="Intermediate", priority=15)
        ]
        * MAX_TARGETS
    ),
    "market_post": PostSkills(
        skills=[PostSkill(name="s" * 100, requirement=max(Requirement, key=len))] * MAX_POST_SKILLS
    ),
    "rank_product_needs": ProductNeedsAnswer(
        needs=["s" * MAX_CANDIDATE_LENGTH] * DEFAULT_MAX_PATH_STEPS
    ),
    "write_step_text": StepText(
        objective="t" * MAX_STEP_TEXT,
        checkpoint="t" * MAX_STEP_TEXT,
        why_now="t" * MAX_STEP_TEXT,
        ai_tip="t" * MAX_STEP_TEXT,
    ),
    "summarize_changes": ChangeSummary(summary="t" * MAX_SUMMARY),
    "review": ReviewAnswer(verdict=Verdict.NOT_YET, hint="h" * MAX_HINT),
}


@pytest.mark.parametrize("node", OUTPUT_LIMITS)
def test_a_limit_holds_the_longest_valid_answer_with_a_margin(node: str) -> None:
    longest = len(LONGEST_ANSWERS[node].model_dump_json()) / CHARACTERS_PER_TOKEN

    assert longest * MARGIN <= output_limit(node, HAIKU)


def test_every_node_that_asks_a_model_has_its_own_limit() -> None:
    agents = Path(__file__).resolve().parents[2] / "app" / "agent"
    asked = {
        node
        for source in agents.glob("*.py")
        for node in re.findall(r'\.ask\(\s*"(\w+)"', source.read_text())
    }

    assert asked == set(OUTPUT_LIMITS)


def test_a_model_that_may_think_first_gets_room_for_it() -> None:
    other = ModelChoice(provider="openai", model="some-model")

    assert output_limit("review", HAIKU) == OUTPUT_LIMITS["review"]
    assert output_limit("review", other) == OUTPUT_LIMITS["review"] + THINKING_ROOM


def test_the_setting_for_an_older_model_caps_every_limit() -> None:
    older = ModelChoice(provider="openai", model="some-older-model")

    assert output_limit("review", older, 4_096) == 4_096
    assert output_limit("review", HAIKU, 4_096) == OUTPUT_LIMITS["review"]


def sent_by(provider: LLMProvider) -> dict[str, Any]:
    """What the provider's real chat class puts in a request limited to 321 tokens."""
    key = SecretStr("test-key")
    [model] = build_chat_models(
        isolated_settings(
            llm_provider=provider,
            llm_model="test-model",
            anthropic_api_key=key,
            openai_api_key=key,
            google_api_key=key,
            openrouter_api_key=key,
        ),
        meter=LogMeter(),
    ).models
    limited: Any = with_output_limit(model, provider, 321)
    messages = [HumanMessage("hi")]
    match provider:
        case "google_genai":
            return limited._prepare_request(messages)["config"].model_dump()
        case "ollama":
            return limited._chat_params(messages)["options"]
        case _:
            return limited._get_request_payload(messages)


@pytest.mark.parametrize(
    ("provider", "parameter"),
    [
        ("anthropic", "max_tokens"),
        ("openai", "max_completion_tokens"),
        ("openrouter", "max_completion_tokens"),
        ("google_genai", "max_output_tokens"),
        ("ollama", "num_predict"),
    ],
)
def test_each_provider_is_sent_the_limit_under_its_own_name(
    provider: LLMProvider, parameter: str
) -> None:
    assert sent_by(provider)[parameter] == 321
