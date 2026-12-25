"""What paid calls cost, in exact US dollars: the price table, the most a call can cost
before it is made, and what it really cost from the usage the provider reports.

Every price has its source and the day it was read: check them before changing a model, and
from time to time. A model that is not in the table has no price: `model_price` answers None
rather than a guess, and the hosted budget refuses such a call.
"""

from dataclasses import dataclass
from datetime import date
from decimal import Decimal

from langchain_core.messages.ai import UsageMetadata

from app.config import LLMProvider, ModelChoice

FREE = Decimal(0)
_MILLION = Decimal(1_000_000)


@dataclass(frozen=True, slots=True)
class TokenPrices:
    """US dollars per million tokens. Without caching prices, cached tokens cost `input`."""

    input: Decimal
    output: Decimal
    cache_read: Decimal | None = None
    cache_write_5m: Decimal | None = None
    cache_write_1h: Decimal | None = None


@dataclass(frozen=True, slots=True)
class ModelPrice:
    """A model's prices, with the higher ones of a prompt over `long_prompt` tokens."""

    prices: TokenPrices
    source: str
    read_on: date | None  # None: not a published price (a local model)
    long_prompt: int | None = None
    long_prompt_prices: TokenPrices | None = None

    def for_prompt(self, input_tokens: int) -> TokenPrices:
        """The prices of a request whose whole prompt, cached part included, is this long."""
        if self.long_prompt is None or self.long_prompt_prices is None:
            return self.prices
        return self.long_prompt_prices if input_tokens > self.long_prompt else self.prices


MODEL_PRICES: dict[tuple[LLMProvider, str], ModelPrice] = {
    ("anthropic", "claude-haiku-5-5"): ModelPrice(
        TokenPrices(
            input=Decimal("0.10"),
            output=Decimal("0.50"),
            cache_read=Decimal("0.01"),
            cache_write_5m=Decimal("0.125"),
            cache_write_1h=Decimal("0.20"),
        ),
        source="https://platform.claude.com/docs/en/about-claude/pricing",
        read_on=date(2026, 12, 25),
        long_prompt=100_000,
        long_prompt_prices=TokenPrices(
            input=Decimal("0.50"),
            output=Decimal("2.50"),
            cache_read=Decimal("0.05"),
            cache_write_5m=Decimal("0.625"),
            cache_write_1h=Decimal("1.00"),
        ),
    ),
}
LOCAL_MODEL = ModelPrice(TokenPrices(FREE, FREE), "runs on our own machine", None)

# Pay as you go; credits of a monthly plan are cheaper and the first 1,000 a month are free,
# so this is the most a credit can cost.
# Source: https://docs.tavily.com/documentation/api-credits, read on 2026-12-25.
TAVILY_CREDIT = Decimal("0.008")
# Credits per search, by `search_depth`. The app never sets `auto_parameters` (2 credits).
# Source: https://docs.tavily.com/documentation/api-reference/endpoint/search, 2026-12-25.
SEARCH_CREDITS = {"basic": 1, "fast": 1, "ultra-fast": 1, "advanced": 2}
# A basic Extract costs 1 credit per 5 pages read, and nothing for a page that fails. Tavily
# charges the credit on every fifth page, so one page costs at most 1.
# Source: https://docs.tavily.com/documentation/api-reference/endpoint/extract, 2026-12-25.
EXTRACT_CREDITS = 1


def model_price(choice: ModelChoice) -> ModelPrice | None:
    """The price of a model; None when it is not known. A local Ollama model is free."""
    if choice.provider == "ollama":
        return LOCAL_MODEL
    return MODEL_PRICES.get((choice.provider, choice.model))


def most_input_tokens(*sent: str) -> int:
    """A count the input tokens of `sent` cannot pass: a token stands for at least one byte
    of text, so its UTF-8 bytes, and room for what the provider adds around it (Anthropic's
    tool instructions take 406 tokens for Haiku 5.5)."""
    return sum(len(text.encode("utf-8", "replace")) for text in sent) + _ADDED_BY_PROVIDER


_ADDED_BY_PROVIDER = 1_000


def most_chat_cost(price: ModelPrice, input_tokens: int, output_tokens: int) -> Decimal:
    """The cost of a call that uses all of `input_tokens` and `output_tokens`."""
    prices = price.for_prompt(input_tokens)
    return (input_tokens * prices.input + output_tokens * prices.output) / _MILLION


def chat_cost(price: ModelPrice, usage: UsageMetadata) -> Decimal | None:
    """What a call cost, from its reported usage. LangChain's `input_tokens` counts the
    cached tokens too, and `output_tokens` the thinking. None when the usage makes no sense (a
    negative count, or no prompt), so that the call counts at its highest cost."""
    details = usage.get("input_token_details", {})
    counts = (usage["output_tokens"], *(n for n in details.values() if isinstance(n, int)))
    if usage["input_tokens"] <= 0 or min(counts) < 0:
        return None
    prices = price.for_prompt(usage["input_tokens"])
    cached = (
        (details.get("cache_read"), prices.cache_read),
        (details.get("cache_creation"), prices.cache_write_5m),
        (details.get("ephemeral_5m_input_tokens"), prices.cache_write_5m),
        (details.get("ephemeral_1h_input_tokens"), prices.cache_write_1h),
    )
    plain = usage["input_tokens"]
    cost = usage["output_tokens"] * prices.output
    for reported, cache_price in cached:
        tokens = reported if isinstance(reported, int) else 0
        plain -= tokens
        cost += tokens * (prices.input if cache_price is None else cache_price)
    return (cost + max(plain, 0) * prices.input) / _MILLION


def credits_cost(credits: int | Decimal) -> Decimal:
    return credits * TAVILY_CREDIT
