"""The LLM provider factory: the one place chat models are built from settings.

Every model gets the configured timeout and bounded retries. The primary model comes
first, then `LLM_FALLBACKS` in order. A provider whose key is unset, or whose integration
package is not installed, is left out: a fresh clone without keys simply has no model,
and every AI call takes its fallback. An unknown provider fails settings validation.
"""

import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any, cast

from langchain.chat_models import init_chat_model
from langchain_core.callbacks import BaseCallbackHandler
from langchain_core.exceptions import OutputParserException
from langchain_core.language_models import BaseChatModel, LanguageModelInput
from langchain_core.runnables import Runnable, RunnableConfig, RunnableLambda
from langchain_core.tracers import LangChainTracer
from langsmith import Client
from pydantic import BaseModel, SecretStr

from app.config import LLMProvider, ModelChoice, Settings
from app.llm.deadline import within_deadline

logger = logging.getLogger(__name__)

OPENROUTER_BASE_URL = "https://openrouter.ai/api/v1"
INTEGRATION_PACKAGES: dict[LLMProvider, str] = {
    "anthropic": "langchain-anthropic",
    "openai": "langchain-openai",
    "google_genai": "langchain-google-genai",
    "ollama": "langchain-ollama",
    "openrouter": "langchain-openai",
}

type InitChatModel = Callable[..., BaseChatModel]


class NoChatModel(LookupError):
    """No chat model is configured: no provider has its key and its package."""


class NoStructuredAnswer(OutputParserException):
    """A model gave no structured answer (it skipped the tool call): unlike a malformed
    answer, a later attempt may well succeed. Its reason is the same: an unusable answer."""


@dataclass(frozen=True, slots=True)
class ChatModels:
    """The configured chat models, primary first, and the tracing callbacks (if any)."""

    models: tuple[BaseChatModel, ...]
    callbacks: tuple[BaseCallbackHandler, ...] = ()

    def structured[S: BaseModel](self, schema: type[S]) -> Runnable[LanguageModelInput, S]:
        """A runnable answering with `schema`, falling through the models in order.

        Raises `NoChatModel` when none is configured. Any error from a model's call or
        from parsing its answer into `schema` moves on to the next model, and so does no
        answer at all (a model that skips the tool call answers None); checks the caller
        makes on a parsed answer run after the chain, so they are not retried.
        """
        if not self.models:
            raise NoChatModel("no chat model is configured")
        answered: Runnable[S | None, S] = RunnableLambda(_answered, name="answered")
        primary, *fallbacks = (
            cast(Runnable[LanguageModelInput, S | None], model.with_structured_output(schema))
            | answered
            for model in self.models
        )
        runnable = primary.with_fallbacks(fallbacks) if fallbacks else primary
        bounded = RunnableLambda(_within_deadline(runnable), name="within_deadline")
        return bounded.with_config(callbacks=list(self.callbacks))


def _within_deadline[I, S](
    runnable: Runnable[I, S],
) -> Callable[[I, RunnableConfig], Awaitable[S]]:
    """The whole chain (retries and fallback models included) under the request's
    overall deadline, so the chain stops when the request must be done."""

    async def call(value: I, config: RunnableConfig) -> S:
        async with within_deadline():
            return await runnable.ainvoke(value, config)

    return call


def _answered[S](answer: S | None) -> S:
    """The structured answer; `NoStructuredAnswer` when None."""
    if answer is None:
        raise NoStructuredAnswer("the model gave no structured answer")
    return answer


def build_chat_models(settings: Settings, init: InitChatModel = init_chat_model) -> ChatModels:
    """The chat models of `settings`; `init` builds one model (a seam for tests)."""
    primary = ModelChoice(provider=settings.llm_provider, model=settings.llm_model)
    models: list[BaseChatModel] = []
    for choice in (primary, *settings.llm_fallbacks):
        connection = _connection(settings, choice.provider)
        if connection is None:
            logger.info("LLM provider %s has no key set: left out", choice.provider)
            continue
        try:
            model = init(
                choice.model,
                timeout=settings.llm_timeout_seconds,
                max_retries=settings.llm_max_retries,
                **connection,
            )
        except ImportError:
            logger.warning(
                "LLM provider %s is not installed: left out (uv add %s)",
                choice.provider,
                INTEGRATION_PACKAGES[choice.provider],
            )
            continue
        models.append(model)
    return ChatModels(tuple(models), _tracing(settings))


def _connection(settings: Settings, provider: LLMProvider) -> dict[str, Any] | None:
    """Provider, key and base URL for `init_chat_model`; None when the key is unset."""

    def keyed(model_provider: str, key: SecretStr | None, **extra: str) -> dict[str, Any] | None:
        if key is None:
            return None
        return {"model_provider": model_provider, "api_key": key, **extra}

    match provider:
        case "anthropic":
            return keyed("anthropic", settings.anthropic_api_key)
        case "openai":
            return keyed("openai", settings.openai_api_key)
        case "google_genai":
            return keyed("google_genai", settings.google_api_key)
        case "openrouter":  # an OpenAI-compatible API at its own base URL
            return keyed("openai", settings.openrouter_api_key, base_url=OPENROUTER_BASE_URL)
        case "ollama":  # a local server: no key
            return {"model_provider": "ollama", "base_url": settings.ollama_base_url}


def _tracing(settings: Settings) -> tuple[BaseCallbackHandler, ...]:
    """A LangSmith tracer when tracing is switched on and has a key; otherwise none."""
    key = settings.langsmith_api_key
    if not settings.langsmith_tracing or key is None:
        return ()
    client = Client(api_key=key.get_secret_value())
    return (LangChainTracer(project_name=settings.langsmith_project, client=client),)
