"""Prices: exact amounts, no guess for an unknown model, a maximum no call can pass."""

from decimal import Decimal

import pytest
from langchain_core.messages.ai import InputTokenDetails, UsageMetadata

from app.config import ModelChoice, Settings
from app.llm.prices import (
    MODEL_PRICES,
    chat_cost,
    credits_cost,
    model_price,
    most_chat_cost,
    most_input_tokens,
)

HAIKU = MODEL_PRICES["anthropic", "claude-haiku-5-5"]


def usage(input_tokens: int, output_tokens: int, **details: int) -> UsageMetadata:
    return UsageMetadata(
        input_tokens=input_tokens,
        output_tokens=output_tokens,
        total_tokens=input_tokens + output_tokens,
        input_token_details=InputTokenDetails(**details),  # pyright: ignore[reportArgumentType]
    )


def test_every_model_the_app_chooses_by_default_has_a_price() -> None:
    defaults = {name: Settings.model_fields[name].default for name in Settings.model_fields}
    primary = ModelChoice(provider=defaults["llm_provider"], model=defaults["llm_model"])

    for choice in (primary, *defaults["llm_fallbacks"]):
        assert model_price(choice) is not None, f"{choice.name} has no price"


def test_an_unknown_model_has_no_price() -> None:
    assert model_price(ModelChoice(provider="anthropic", model="claude-haiku-5")) is None
    assert model_price(ModelChoice(provider="openrouter", model="claude-haiku-5-5")) is None


def test_a_local_model_costs_nothing() -> None:
    price = model_price(ModelChoice(provider="ollama", model="anything"))

    assert price is not None
    assert most_chat_cost(price, 10_000, 10_000) == 0


@pytest.mark.parametrize(
    ("reported", "cost"),
    [
        (usage(1_000, 200), "0.0002"),
        # Cached tokens are part of the input tokens, at their own prices.
        (usage(1_000, 200, cache_read=400), "0.000164"),
        (usage(1_000, 0, cache_creation=0, ephemeral_5m_input_tokens=1_000), "0.000125"),
        (usage(1_000, 0, cache_creation=0, ephemeral_1h_input_tokens=1_000), "0.0002"),
        # The higher prices start over 100,000 tokens, the cached ones included.
        (usage(100_000, 0), "0.01"),
        (usage(100_001, 0, cache_read=100_001), "0.00500005"),
        (usage(200_000, 1_000), "0.1025"),
    ],
)
def test_the_real_cost_is_exact(reported: UsageMetadata, cost: str) -> None:
    assert chat_cost(HAIKU, reported) == Decimal(cost)


@pytest.mark.parametrize(
    "reported",
    [
        usage(-1_000, 200),
        usage(1_000, -200),
        usage(0, 200),  # there is always a prompt
        usage(1_000, 200, cache_read=-400),
        usage(1_000, 200, cache_creation=0, ephemeral_1h_input_tokens=-1),
    ],
)
def test_usage_that_makes_no_sense_gives_no_cost(reported: UsageMetadata) -> None:
    assert chat_cost(HAIKU, reported) is None


def test_the_most_a_call_can_cost_counts_a_token_per_byte_and_the_whole_output() -> None:
    tokens = most_input_tokens("héllo", "日本")

    assert tokens == 6 + 6 + 1_000
    assert most_chat_cost(HAIKU, tokens, 2_000) == Decimal("0.0011012")


def test_a_tavily_credit_costs_its_pay_as_you_go_price() -> None:
    assert credits_cost(2) == Decimal("0.016")
