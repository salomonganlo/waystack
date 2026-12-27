"""The LLM provider factory: the one place chat models are built from settings.

Every model gets the configured timeout, in the form its client honours, and an output limit
per kind of call (`output_limits`). The bounded retries are the app's own (`retries`), not the
clients', so that every attempt passes `metered` (`paid_calls`). The primary model comes first, then
`LLM_FALLBACKS` in order. All five providers' integration packages are runtime
dependencies, so none needs an extra install. A provider whose key is unset, whose
model cannot be built (or, defensively, whose package is missing) is left out: a fresh
clone without keys simply has no model, and every AI call takes its fallback.
An unknown provider fails settings validation.
"""

import asyncio
import json
import logging
from collections.abc import AsyncGenerator, Callable, Iterable
from contextlib import asynccontextmanager
from dataclasses import dataclass, field, replace
from typing import Any, cast

from langchain.chat_models import init_chat_model
from langchain_core.callbacks import AsyncCallbackHandler, BaseCallbackHandler
from langchain_core.language_models import BaseChatModel, LanguageModelInput
from langchain_core.messages import AIMessage
from langchain_core.messages.ai import UsageMetadata
from langchain_core.outputs import ChatGeneration, LLMResult
from langchain_core.prompt_values import PromptValue
from langchain_core.prompts import ChatPromptTemplate
from langchain_core.runnables import Runnable, RunnableConfig, RunnableLambda
from langsmith import Client, tracing_context  # pyright: ignore[reportUnknownVariableType]
from langsmith.run_helpers import get_current_run_tree
from openai import LengthFinishReasonError
from pydantic import BaseModel, SecretStr

from app.config import LLMProvider, ModelChoice, Settings
from app.domain.safe_input import is_storable
from app.llm.deadline import within_deadline
from app.llm.failures import (
    AIFailure,
    AIOutage,
    AIResult,
    CallRefused,
    CutOffAnswer,
    ModelSwitch,
    NoChatModel,
    NoStructuredAnswer,
    SkippedModel,
    UnstorableAnswer,
    failure_reason,
    is_final,
)
from app.llm.output_limits import output_limit, with_output_limit
from app.llm.paid_calls import CallMeter, LogMeter, Outcome, PaidCall, metered
from app.llm.prices import chat_cost, model_price, most_chat_cost, most_input_tokens
from app.llm.retries import retry_delay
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
    max_retries: int = 0  # per model, after its first attempt; Ollama is never retried
    max_output_tokens: int | None = None  # caps every call's own output limit
    # Hears of every attempt, and may refuse it.
    meter: CallMeter = field(default_factory=LogMeter, compare=False)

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
            refused = isinstance(error, CallRefused)
            failure = AIFailure(failure_reason(error), is_final(error), refused)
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

        async def walk(
            values: dict[str, Any], config: RunnableConfig
        ) -> tuple[S, ModelChoice | None]:
            first_error: Exception | None = None
            async with within_deadline():
                asked = await prompt.ainvoke(values, config)
                for index, model in enumerate(self.models):
                    named = self.choices[index] if index < len(self.choices) else None
                    try:
                        return await self._attempts(
                            node, model, named, schema, asked, config
                        ), named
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

    async def _attempts[S: BaseModel](
        self,
        node: str,
        model: BaseChatModel,
        named: ModelChoice | None,
        schema: type[S],
        asked: PromptValue,
        config: RunnableConfig,
    ) -> S:
        """One model's answer, tried again after a passing failure at most `max_retries`
        times. Each attempt is metered by itself; a refused one is not tried again."""
        provider, name, most = "unknown", "unknown", None
        price = None if named is None else model_price(named)
        if named is not None:
            provider, name = named.provider, named.model
            limit = output_limit(node, named, self.max_output_tokens)
            model = with_output_limit(model, named.provider, limit)
            if price is not None:
                sent = (asked.to_string(), json.dumps(schema.model_json_schema()))
                most = most_chat_cost(price, most_input_tokens(*sent), limit)
        structured = cast(
            Runnable[LanguageModelInput, S | None], model.with_structured_output(schema)
        )
        answered: Runnable[S | None, S] = RunnableLambda(_answered, name="answered")
        chain = structured | answered
        retries = 0 if provider == "ollama" else self.max_retries

        for retries_made in range(retries + 1):
            response = _Response()
            try:
                async with metered(self.meter, PaidCall(node, provider, name, most)) as attempt:
                    try:
                        answer = await chain.with_config(callbacks=[response]).ainvoke(
                            asked, config
                        )
                    finally:
                        if response.arrived:
                            attempt.outcome = Outcome.ANSWERED
                        if response.usage is not None and price is not None:
                            attempt.cost = chat_cost(price, response.usage)
                if response.cut_off:  # it may still parse, with its end missing
                    raise CutOffAnswer("the answer reached its output limit")
                return answer
            except Exception as error:
                if response.cut_off and not isinstance(error, CutOffAnswer):
                    raise CutOffAnswer("the answer reached its output limit") from error
                delay = retry_delay(error, retries_made) if retries_made < retries else None
                if delay is None:
                    raise
            await asyncio.sleep(delay)
        raise AssertionError("the last attempt returns or raises")  # pragma: no cover


class _Response(AsyncCallbackHandler):
    """What the provider says about one response, read before the answer is parsed: an
    unusable answer is paid for too."""

    def __init__(self) -> None:
        self.arrived = False
        self.cut_off = False
        self.usage: UsageMetadata | None = None  # None when the provider reported none

    async def on_llm_end(self, response: LLMResult, **kwargs: Any) -> None:
        self.arrived = True
        match response.generations:
            case [[ChatGeneration(message=AIMessage() as message), *_], *_]:
                metadata = message.response_metadata
                self.cut_off = "length" in (
                    metadata.get("normalized_finish_reason"),
                    metadata.get("done_reason"),  # Ollama's own
                )
                # All zeros is how an integration reads a response without usage.
                if message.usage_metadata and message.usage_metadata["total_tokens"]:
                    self.usage = message.usage_metadata
            case _:
                pass

    async def on_llm_error(self, error: BaseException, **kwargs: Any) -> None:
        """OpenAI's client raises on a cut-off answer, which it holds."""
        if isinstance(error, LengthFinishReasonError):
            self.arrived = self.cut_off = True
            if used := error.completion.usage:
                self.usage = UsageMetadata(
                    input_tokens=used.prompt_tokens,
                    output_tokens=used.completion_tokens,
                    total_tokens=used.total_tokens,
                )


def _answered[S: BaseModel](answer: S | None) -> S:
    """The structured answer; `NoStructuredAnswer` when None, `UnstorableAnswer` when the
    database could not store its text."""
    if answer is None:
        raise NoStructuredAnswer("the model gave no structured answer")
    if not _is_storable(answer.model_dump()):
        raise UnstorableAnswer("the answer has a character that is not text")
    return answer


def _is_storable(value: object) -> bool:
    match value:
        case str():
            return is_storable(value)
        case dict():
            return all(map(_is_storable, cast(dict[str, object], value).values()))
        case list() | tuple() | set() | frozenset():
            return all(map(_is_storable, cast(Iterable[object], value)))
        case _:
            return True


def build_chat_models(
    settings: Settings, *, meter: CallMeter, init: InitChatModel = init_chat_model
) -> ChatModels:
    """The chat models of `settings`; `init` builds one model (a seam for tests), and `meter`
    hears of every attempt at a call: the app's ledger, so it has no default to forget."""
    models: list[BaseChatModel] = []
    built: list[ModelChoice] = []
    for choice in settings.model_choices:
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
        max_retries=settings.llm_max_retries,
        max_output_tokens=settings.llm_max_output_tokens,
        meter=meter,
    )


def _limits(settings: Settings, provider: LLMProvider) -> dict[str, Any]:
    """The timeout in the form the provider's chat model honours, and its client's own
    retries turned off: `ChatModels` retries, so that each attempt is metered.

    `ChatOllama` has no `timeout` or `max_retries` fields (it never retries): its timeout
    goes to the underlying HTTP client instead. `ChatGoogleGenerativeAI` counts attempts,
    not retries, and reads 0 as the SDK's default of several.
    """
    if provider == "ollama":
        return {"client_kwargs": {"timeout": settings.llm_timeout_seconds}}
    attempts_only = 1 if provider == "google_genai" else 0
    return {"timeout": settings.llm_timeout_seconds, "max_retries": attempts_only}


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
