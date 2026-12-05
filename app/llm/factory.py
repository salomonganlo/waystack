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
from collections.abc import AsyncGenerator, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import Any, cast

from langchain.chat_models import init_chat_model
from langchain_core.callbacks import BaseCallbackHandler
from langchain_core.exceptions import OutputParserException
from langchain_core.language_models import BaseChatModel, LanguageModelInput
from langchain_core.runnables import Runnable, RunnableConfig, RunnableLambda
from langsmith import Client, tracing_context  # pyright: ignore[reportUnknownVariableType]
from langsmith.run_helpers import get_current_run_tree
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
class LangSmithTracing:
    """Where traces go when tracing is on: a LangSmith client and its project."""

    client: Client
    project: str


@dataclass(frozen=True, slots=True)
class ChatModels:
    """The configured chat models, primary first; the LangSmith tracing, if switched on;
    and extra callbacks (tests record runs with them)."""

    models: tuple[BaseChatModel, ...]
    callbacks: tuple[BaseCallbackHandler, ...] = ()
    choices: tuple[ModelChoice, ...] = ()  # the provider and model of each of `models`
    tracing: LangSmithTracing | None = None

    @asynccontextmanager
    async def tracing_scope(self) -> AsyncGenerator[None]:
        """The scope of one AI request's tracing: the app setting is the one switch.

        Off, LangChain's own env-driven tracing is disabled, so a shell-exported
        `LANGSMITH_TRACING` or `LANGCHAIN_TRACING_V2` sends nothing. On, LangChain traces
        the request's runs to the configured client and project, and only through this
        scope, so no run is sent twice. Inside a run that is already being traced (an
        experiment's target) the scope changes nothing. It never awaits: it is async
        only to join the `async with` of the AI entry functions.
        """
        if get_current_run_tree() is not None:
            yield
        elif self.tracing is None:
            with tracing_context(enabled=False):
                yield
        else:
            with tracing_context(
                enabled=True, client=self.tracing.client, project_name=self.tracing.project
            ):
                yield

    def _trace_metadata(self, node: str) -> dict[str, str]:
        """What a run says about itself: its node and the primary model. Never a key."""
        if not self.choices:
            return {"node": node}
        primary = self.choices[0]
        return {"node": node, "provider": primary.provider, "model": primary.model}

    async def record_outcome(self, node: str, reason: str | None) -> None:
        """Marks `node`'s trace with how it ended: `ai`, or `fallback` and why (`reason` is
        the developer-facing failure reason, as shown in the notice)."""
        outcome = "ai" if reason is None else "fallback"
        metadata = {**self._trace_metadata(node), "outcome": outcome}
        if reason is not None:
            metadata["failure_reason"] = reason
        marker: Runnable[None, None] = RunnableLambda(lambda _: None, name=f"{node}.outcome")
        await marker.ainvoke(
            None,
            RunnableConfig(
                callbacks=list(self.callbacks), tags=[node, f"outcome:{outcome}"], metadata=metadata
            ),
        )

    def structured[S: BaseModel](
        self, schema: type[S], *, node: str
    ) -> Runnable[LanguageModelInput, S]:
        """A runnable answering with `schema`, falling through the models in order.
        Its run is named `node` and tagged with it, the provider and the model.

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

        metadata = self._trace_metadata(node)
        bounded = RunnableLambda(within_the_deadline, name="within_deadline")
        return bounded.with_config(
            callbacks=list(self.callbacks),
            run_name=node,
            tags=[node, *(f"{key}:{value}" for key, value in metadata.items() if key != "node")],
            metadata=metadata,
        )


def _answered[S](answer: S | None) -> S:
    """The structured answer; `NoStructuredAnswer` when None."""
    if answer is None:
        raise NoStructuredAnswer("the model gave no structured answer")
    return answer


def build_chat_models(settings: Settings, init: InitChatModel = init_chat_model) -> ChatModels:
    """The chat models of `settings`; `init` builds one model (a seam for tests)."""
    primary = ModelChoice(provider=settings.llm_provider, model=settings.llm_model)
    models: list[BaseChatModel] = []
    built: list[ModelChoice] = []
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
        built.append(choice)
    return ChatModels(tuple(models), choices=tuple(built), tracing=_tracing(settings))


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


def _tracing(settings: Settings) -> LangSmithTracing | None:
    """LangSmith tracing when it is switched on and has a key; otherwise none."""
    key = settings.langsmith_api_key
    if not settings.langsmith_tracing or key is None:
        return None
    return LangSmithTracing(Client(api_key=key.get_secret_value()), settings.langsmith_project)
