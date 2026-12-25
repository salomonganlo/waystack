"""The most tokens one chat call may answer with, per kind of call (the graph node).

Without a limit a call can write as much as its model allows (128,000 tokens for Claude
Haiku 5.5), so its cost would have no useful bound. Each limit holds the longest answer the
node accepts, with a margin: `tests/unit/test_output_limits.py` builds those answers.
"""

from langchain_core.language_models import BaseChatModel

from app.config import LLMProvider, ModelChoice

OUTPUT_LIMITS = {
    "ask_follow_ups": 4_096,  # 3 questions of 200 characters with 5 options each
    "interpret_goal": 2_048,  # 15 target skills
    "market_post": 4_096,  # 60 skills
    "rank_product_needs": 2_048,  # 40 skill names
    "write_step_text": 2_048,  # 4 texts of 400 characters
    "summarize_changes": 1_024,  # 600 characters
    "review": 1_024,  # a hint of 300 characters
}
DEFAULT_OUTPUT_LIMIT = 4_096

# Providers count a model's thinking as output. The app forces the tool call of these models,
# and then they answer without thinking (platform.claude.com, "Adaptive thinking", read on
# 2026-12-25). Any other model may think first, and gets room for it: more than a model writes
# within the default 4-second timeout.
ANSWERS_WITHOUT_THINKING = frozenset({("anthropic", "claude-haiku-5-5")})
THINKING_ROOM = 8_192

# The chat model field each provider's integration sends as its output limit.
_LIMIT_FIELDS: dict[LLMProvider, str] = {
    "anthropic": "max_tokens",
    "openai": "max_tokens",  # sent as `max_completion_tokens`
    "openrouter": "max_tokens",  # the same client; OpenRouter reads both names alike
    "google_genai": "max_output_tokens",
    "ollama": "num_predict",
}


def output_limit(node: str, choice: ModelChoice, most: int | None = None) -> int:
    """The output limit of `node`'s call to the model `choice`: at most `most`
    (`LLM_MAX_OUTPUT_TOKENS`), for a model that refuses a request for more than it can write."""
    limit = OUTPUT_LIMITS.get(node, DEFAULT_OUTPUT_LIMIT)
    if (choice.provider, choice.model) not in ANSWERS_WITHOUT_THINKING:
        limit += THINKING_ROOM
    return limit if most is None else min(limit, most)


def with_output_limit(model: BaseChatModel, provider: LLMProvider, tokens: int) -> BaseChatModel:
    """A copy of `model` answering with at most `tokens` tokens. The copy keeps the client
    `model` was built with, except for Anthropic: LangChain makes that SDK client at the first
    call, so each copy makes its own, over one shared connection pool."""
    return model.model_copy(update={_LIMIT_FIELDS[provider]: tokens})
