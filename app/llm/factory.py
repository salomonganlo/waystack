"""The LLM provider factory: the one place chat models are built from settings.

Every model gets the configured timeout, in the form its client honours; all but Ollama,
which never retries, also get the bounded retries. The primary model comes first, then
`LLM_FALLBACKS` in order. All five providers' integration packages are runtime
dependencies, so none needs an extra install. A provider whose key is unset, whose
model cannot be built (or, defensively, whose package is missing) is left out: a fresh
clone without keys simply has no model, and every AI call takes its fallback.
An unknown provider fails settings validation.
"""

import logging
from collections.abc import Callable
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
        makes on a parsed answer run after the chain, so they are not retried. The
        runnable is async only (`ainvoke`), and bounded by the request's overall deadline.
        """
        if not self.models:
            raise NoChatModel("no chat model is configured")
        answered: Runnable[S | None, S] = RunnableLambda(_answered, name="answered")
        primary, *fallbacks = (
            cast(Runnable[LanguageModelInput, S | None], model.with_structured_output(schema))
            | answered
            for model in self.models
        )
        chain = primary.with_fallbacks(fallbacks) if fallbacks else primary

        async def within_the_deadline(value: LanguageModelInput, config: RunnableConfig) -> S:
            """The whole chain, retries and fallbacks included, under the request's deadline."""
            async with within_deadline():
                return await chain.ainvoke(value, config)

        bounded = RunnableLambda(within_the_deadline, name="within_deadline")
        return bounded.with_config(callbacks=list(self.callbacks))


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
            model = init(choice.model, **_limits(settings, choice.provider), **connection)
        except ImportError:
            logger.warning(
                "LLM provider %s: its integration package is missing: left out (run uv sync)",
                choice.provider,
            )
            continue
        except Exception as error:  # any construction error: the message may quote a key
            logger.warning(
                "LLM provider %s could not be set up (%s): left out",
                choice.provider,
                type(error).__name__,
            )
            continue
        models.append(model)
    return ChatModels(tuple(models), _tracing(settings))


def _limits(settings: Settings, provider: LLMProvider) -> dict[str, Any]:
    """Timeout and retry bound in the form the provider's chat model honours.

    `ChatOllama` has no `timeout` or `max_retries` fields (it never retries): its
    timeout goes to the underlying HTTP client instead, and a failed call is left to
    the next model of the chain. `ChatGoogleGenerativeAI` counts attempts, not retries
    (and reads 0 as the SDK's default of several), so it gets one more than the retries.
    """
    if provider == "ollama":
        return {"client_kwargs": {"timeout": settings.llm_timeout_seconds}}
    if provider == "google_genai":
        attempts = settings.llm_max_retries + 1
        return {"timeout": settings.llm_timeout_seconds, "max_retries": attempts}
    return {"timeout": settings.llm_timeout_seconds, "max_retries": settings.llm_max_retries}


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
