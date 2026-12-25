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
from collections.abc import AsyncGenerator, Callable, Iterable
from contextlib import asynccontextmanager
from dataclasses import dataclass, replace
from typing import Any, cast

from langchain.chat_models import init_chat_model
from langchain_core.callbacks import BaseCallbackHandler
from langchain_core.language_models import BaseChatModel, LanguageModelInput
from langchain_core.prompts import ChatPromptTemplate
from langchain_core.runnables import Runnable, RunnableConfig, RunnableLambda
from langsmith import Client, tracing_context  # pyright: ignore[reportUnknownVariableType]
from langsmith.run_helpers import get_current_run_tree
from pydantic import BaseModel, SecretStr

from app.config import LLMProvider, ModelChoice, Settings
from app.llm.deadline import within_deadline
from app.llm.failures import (
    AIFailure,
    AIOutage,
    AIResult,
    ModelSwitch,
    NoChatModel,
    NoStructuredAnswer,
    SkippedModel,
    UnstorableAnswer,
    failure_reason,
    is_final,
)
from app.llm.switches import record_switch

logger = logging.getLogger(__name__)

OPENROUTER_BASE_URL = "https://openrouter.ai/api/v1"
type InitChatModel = Callable[..., BaseChatModel]


@dataclass(frozen=True, slots=True)
class LangSmithTracing:
    """Where traces go when tracing is on: a LangSmith client and its project."""

    client: Client
    project: str


@dataclass(frozen=True, slots=True)
class ChatModels:
    """The configured chat models, primary first; the LangSmith tracing, if switched on;
    extra callbacks (tests record runs with them); and the demo outage switch, the only
    one. The switch turns the LLM off: `ask` reads it, and the evidence review skips the
    linked-page read (it only feeds the AI review). Tavily searches (market posts, step
    resources) still run."""

    models: tuple[BaseChatModel, ...]
    callbacks: tuple[BaseCallbackHandler, ...] = ()
    choices: tuple[ModelChoice, ...] = ()  # the provider and model of each of `models`
    tracing: LangSmithTracing | None = None
    outage: bool = False  # the demo switch: every LLM call fails; Tavily searches still run

    @property
    def distinct_choices(self) -> tuple[ModelChoice, ...]:
        """Each configured `provider:model` once, in order: a model that `LLM_FALLBACKS`
        repeats is still one choice for the developer (#191)."""
        return tuple(dict.fromkeys(self.choices))

    def preferring(self, choice: str | None) -> "ChatModels":
        """The same models with the `provider:model` `choice` first and the rest in
        configured order. No choice, or one no longer configured, keeps the order."""
        names = [named.name for named in self.choices]
        if choice not in names or names.index(choice) == 0:
            return self  # the order stands
        first = names.index(choice)
        order = sorted(range(len(self.models)), key=lambda index: index != first)  # stable
        return replace(
            self,
            models=tuple(self.models[index] for index in order),
            choices=tuple(self.choices[index] for index in order),
        )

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

    async def _record_outcome(self, node: str, reason: str | None) -> None:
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

    async def ask[S: BaseModel, T](
        self,
        node: str,
        prompt: ChatPromptTemplate,
        schema: type[S],
        inputs: dict[str, Any],
        *,
        validate: Callable[[S], T],
        fallback: T,
    ) -> AIResult[T]:
        """One AI call of graph node `node`: `prompt` filled from `inputs`, answered with
        `schema` by the first model that can, then checked by `validate`.

        Never raises: when the call fails for any reason, the result holds `fallback`
        and the `AIFailure`. A failing model is skipped for the next one (an error from
        the call, an unparsable answer, or no answer at all: a model that skips the tool
        call answers None); `validate` runs once on the answer, so its failure is not
        retried on another model. The walk, retries included, is bounded by the
        request's overall deadline. The run is named and tagged `node`, with the
        provider and the model; its outcome is recorded for the trace.
        """
        skipped: list[SkippedModel] = []
        try:
            if self.outage:
                raise AIOutage
            answer, answered_by = await self._walk(node, prompt, schema, inputs, skipped)
            value = validate(answer)
        except Exception as error:  # every failure has the same fallback
            failure = AIFailure(failure_reason(error), is_final(error))
            # The class name only: a provider's message may quote the request or the key.
            logger.warning("%s fell back (%s): %s", node, type(error).__name__, failure.reason)
            await self._record_outcome(node, failure.reason)
            return AIResult(fallback, failure, skipped=tuple(skipped))
        await self._record_outcome(node, None)
        # A failed walk gives the fallback above: no switch, so a deadline that cut a
        # slow first model off never shows one (that model is not in `skipped`).
        if skipped and skipped[0].model and answered_by:
            record_switch(ModelSwitch(skipped[0].model, skipped[0].reason, answered_by))
        return AIResult(value, None, answered_by, tuple(skipped))

    async def _walk[S: BaseModel](
        self,
        node: str,
        prompt: ChatPromptTemplate,
        schema: type[S],
        inputs: dict[str, Any],
        skipped: list[SkippedModel],
    ) -> tuple[S, ModelChoice | None]:
        """The first model's answer with its name, trying the models in order; each one
        that fails is added to `skipped`. When none answers, raises the first error."""
        answered: Runnable[S | None, S] = RunnableLambda(_answered, name="answered")

        async def walk(
            values: dict[str, Any], config: RunnableConfig
        ) -> tuple[S, ModelChoice | None]:
            first_error: Exception | None = None
            async with within_deadline():
                for index, model in enumerate(self.models):
                    named = self.choices[index] if index < len(self.choices) else None
                    structured = cast(
                        Runnable[LanguageModelInput, S | None], model.with_structured_output(schema)
                    )
                    chain = prompt | structured | answered
                    try:
                        return await chain.ainvoke(values, config), named
                    except Exception as error:  # this model failed: on to the next
                        first_error = first_error or error
                        skipped.append(SkippedModel(named, failure_reason(error)))
            raise first_error or NoChatModel("no chat model is configured")

        metadata = self._trace_metadata(node)
        return await RunnableLambda(walk, name=node).ainvoke(
            inputs,
            RunnableConfig(
                callbacks=list(self.callbacks),
                run_name=node,
                tags=[
                    node,
                    *(f"{key}:{value}" for key, value in metadata.items() if key != "node"),
                ],
                metadata=metadata,
            ),
        )


def _answered[S: BaseModel](answer: S | None) -> S:
    """The structured answer; `NoStructuredAnswer` when None, `UnstorableAnswer` when the
    database could not store its text."""
    if answer is None:
        raise NoStructuredAnswer("the model gave no structured answer")
    if _has_nul(answer.model_dump()):
        raise UnstorableAnswer("the answer has a NUL character")
    return answer


def _has_nul(value: object) -> bool:
    match value:
        case str():
            return "\x00" in value
        case dict():
            return any(map(_has_nul, cast(dict[str, object], value).values()))
        case list() | tuple() | set() | frozenset():
            return any(map(_has_nul, cast(Iterable[object], value)))
        case _:
            return False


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
    return ChatModels(
        tuple(models),
        choices=tuple(built),
        tracing=_tracing(settings),
        outage=settings.ai_outage,
    )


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


def provider_has_credentials(settings: Settings, provider: LLMProvider) -> bool:
    """False when `provider` needs a key that is unset (the model is then left out)."""
    return _connection(settings, provider) is not None


def _tracing(settings: Settings) -> LangSmithTracing | None:
    """LangSmith tracing when it is switched on and has a key; otherwise none."""
    key = settings.langsmith_api_key
    if not settings.langsmith_tracing or key is None:
        return None
    return LangSmithTracing(Client(api_key=key.get_secret_value()), settings.langsmith_project)
