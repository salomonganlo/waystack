"""Every paid call passes the meter: each attempt is announced with its maximum and settled
with its real cost, and a refused one is never made. The Anthropic and OpenAI calls run the
real chat classes and SDKs over a fake transport: no network."""

import asyncio
import json
import logging
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any

import httpx
import httpx2
import pytest
from google.genai.errors import ClientError, ServerError
from langchain_anthropic import ChatAnthropic
from langchain_core.language_models import BaseChatModel
from langchain_core.prompts import ChatPromptTemplate
from langchain_google_genai.chat_models import (
    _handle_client_error,  # pyright: ignore[reportPrivateUsage]
    _handle_server_error,  # pyright: ignore[reportPrivateUsage]
)
from langchain_openai import ChatOpenAI
from langchain_tavily._utilities import TavilyExtractAPIWrapper, TavilySearchAPIWrapper
from pydantic import BaseModel, SecretStr

from app.agent.market import MarketBrief, MarketContext, check_market
from app.agent.path_enrichment import EnricherContext, PathBrief, StepBrief, enrich_path
from app.config import ModelChoice
from app.domain.market import PostSearch
from app.domain.profile import GoalType, LearningFormat, Level
from app.llm import factory
from app.llm.deadline import overall_deadline, within_deadline
from app.llm.factory import ChatModels
from app.llm.failures import FAILED, REFUSED_KEY, TIMED_OUT, UNUSABLE_ANSWER, AIResult, CallRefused
from app.llm.paid_calls import LogMeter, Outcome, PaidCall, metered
from app.llm.retries import retry_delay
from app.llm.tavily import build_link_reader, build_market_search, build_resource_search
from tests.conftest import TODAY, FakeChatModel, isolated_settings, server_error

HAIKU = ModelChoice(provider="anthropic", model="claude-haiku-5-5")
OTHER = ModelChoice(provider="openai", model="gpt-test")
LOCAL = ModelChoice(provider="ollama", model="llama-test")
PROMPT = ChatPromptTemplate.from_messages([("human", "Greet {name}")])
LIMIT_REACHED = "your AI allowance is used up"


class Greeting(BaseModel):
    text: str


@dataclass
class FakeMeter:
    """Keeps what it hears; refuses the calls to the providers of `refuse`."""

    refuse: frozenset[str] = frozenset()
    announced: list[PaidCall] = field(default_factory=list[PaidCall])
    settled: list[tuple[PaidCall, Outcome, Decimal | None]] = field(
        default_factory=list[tuple[PaidCall, Outcome, Decimal | None]]
    )

    async def before(self, call: PaidCall) -> None:
        if call.provider in self.refuse:
            raise CallRefused(LIMIT_REACHED)
        self.announced.append(call)

    async def after(self, call: PaidCall, outcome: Outcome, cost: Decimal | None) -> None:
        await asyncio.sleep(0)  # as a ledger that writes to a database
        self.settled.append((call, outcome, cost))

    @property
    def outcomes(self) -> list[tuple[Outcome, Decimal | None]]:
        return [(outcome, cost) for _, outcome, cost in self.settled]


type Reply = httpx2.Response | Exception


@dataclass
class FakeProvider:
    """A provider's server: answers each request with the next of `replies`."""

    replies: list[Reply]
    requests: list[dict[str, Any]] = field(default_factory=list[dict[str, Any]])

    def __call__(self, request: httpx2.Request) -> httpx2.Response:
        self.requests.append(json.loads(request.content))
        reply = self.replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return reply

    @property
    def client(self) -> httpx2.AsyncClient:
        return httpx2.AsyncClient(transport=httpx2.MockTransport(self))


def anthropic_answer(
    answer: dict[str, Any], stop_reason: str = "tool_use", usage: dict[str, Any] | None = None
) -> httpx2.Response:
    """A Messages API response that calls the `Greeting` tool."""
    return httpx2.Response(
        200,
        json={
            "id": "msg_test",
            "type": "message",
            "role": "assistant",
            "model": HAIKU.model,
            "content": [
                {"type": "tool_use", "id": "toolu_test", "name": "Greeting", "input": answer}
            ],
            "stop_reason": stop_reason,
            "stop_sequence": None,
            "usage": usage or {"input_tokens": 0, "output_tokens": 0},
        },
    )


USED = {"input_tokens": 600, "output_tokens": 200, "cache_read_input_tokens": 400}
USED_COST = Decimal("0.000164")
GOOD = {"text": "hi"}


def haiku(provider: FakeProvider) -> BaseChatModel:
    return ChatAnthropic(  # pyright: ignore[reportCallIssue]
        model=HAIKU.model,  # pyright: ignore[reportCallIssue]
        api_key=SecretStr("test-key"),
        max_retries=0,
        http_async_client=provider.client,
    )


def failed(status: int, **headers: str) -> httpx2.Response:
    return httpx2.Response(status, json={"error": {"message": "no"}}, headers=headers)


def ask(models: ChatModels) -> AIResult[str]:
    return asyncio.run(
        models.ask(
            "greet", PROMPT, Greeting, {"name": "Ada"}, validate=lambda g: g.text, fallback="fixed"
        )
    )


@pytest.fixture
def waits(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    """The delays between attempts, not waited for."""
    waited: list[float] = []

    def delay(error: Exception, retries_made: int) -> float | None:
        seconds = retry_delay(error, retries_made)
        if seconds is None:
            return None
        waited.append(seconds)
        return 0.0

    monkeypatch.setattr(factory, "retry_delay", delay)
    return waited


def test_a_chat_call_is_announced_with_its_maximum_and_settled_with_its_real_cost() -> None:
    meter, provider = FakeMeter(), FakeProvider([anthropic_answer(GOOD, usage=USED)])

    result = ask(ChatModels((haiku(provider),), choices=(HAIKU,), meter=meter))

    assert result.value == "hi"
    [call] = meter.announced
    assert (call.kind, call.provider, call.model) == ("greet", "anthropic", "claude-haiku-5-5")
    assert call.most is not None and call.most > USED_COST
    assert meter.settled == [(call, Outcome.ANSWERED, USED_COST)]
    assert provider.requests[0]["max_tokens"] == 4_096


def test_the_output_cap_of_the_settings_reaches_the_request() -> None:
    settings = isolated_settings(llm_max_output_tokens=900)
    provider = FakeProvider([anthropic_answer(GOOD)])
    capped = factory.build_chat_models(settings, meter=LogMeter()).max_output_tokens

    ask(ChatModels((haiku(provider),), choices=(HAIKU,), max_output_tokens=capped))

    assert provider.requests[0]["max_tokens"] == 900


def test_without_reported_usage_the_maximum_counts() -> None:
    meter, provider = FakeMeter(), FakeProvider([anthropic_answer(GOOD)])

    ask(ChatModels((haiku(provider),), choices=(HAIKU,), meter=meter))

    assert meter.outcomes == [(Outcome.ANSWERED, meter.announced[0].most)]


def test_an_unusable_answer_costs_what_it_used() -> None:
    meter = FakeMeter()
    provider = FakeProvider([anthropic_answer({"wrong": 1}, usage=USED)])

    result = ask(ChatModels((haiku(provider),), choices=(HAIKU,), max_retries=2, meter=meter))

    assert result.reason == UNUSABLE_ANSWER
    assert meter.outcomes == [(Outcome.ANSWERED, USED_COST)]


@pytest.mark.parametrize("answer", [GOOD, {}], ids=["parses anyway", "does not parse"])
def test_a_cut_off_answer_falls_back(answer: dict[str, Any]) -> None:
    meter = FakeMeter()
    provider = FakeProvider([anthropic_answer(answer, "max_tokens", USED)])

    result = ask(ChatModels((haiku(provider),), choices=(HAIKU,), max_retries=2, meter=meter))

    assert (result.value, result.reason) == ("fixed", UNUSABLE_ANSWER)
    assert meter.outcomes == [(Outcome.ANSWERED, USED_COST)]


def test_an_openai_answer_cut_off_falls_back_too() -> None:
    completion = {
        "id": "chatcmpl-test",
        "object": "chat.completion",
        "created": 0,
        "model": OTHER.model,
        "choices": [
            {
                "index": 0,
                "finish_reason": "length",
                "message": {"role": "assistant", "content": '{"text": "h'},
            }
        ],
        "usage": {"prompt_tokens": 50, "completion_tokens": 9, "total_tokens": 59},
    }
    meter, provider = FakeMeter(), FakeProvider([httpx2.Response(200, json=completion)])
    model = ChatOpenAI(
        model=OTHER.model,
        api_key=SecretStr("test-key"),
        max_retries=0,
        http_async_client=provider.client,
    )

    result = ask(ChatModels((model,), choices=(OTHER,), max_retries=2, meter=meter))

    assert (result.value, result.reason) == ("fixed", UNUSABLE_ANSWER)
    assert meter.outcomes == [(Outcome.ANSWERED, None)]  # its price is not known


def test_each_retry_is_an_attempt_of_its_own(waits: list[float]) -> None:
    meter = FakeMeter()
    timeout = httpx2.ReadTimeout("slow")
    provider = FakeProvider([timeout, failed(529), anthropic_answer(GOOD, usage=USED)])

    result = ask(ChatModels((haiku(provider),), choices=(HAIKU,), max_retries=2, meter=meter))

    assert result.value == "hi"
    assert result.skipped == ()
    assert len({call.id for call in meter.announced}) == 3
    most = meter.announced[0].most
    assert meter.outcomes == [
        (Outcome.UNCERTAIN, most),
        (Outcome.UNCERTAIN, most),
        (Outcome.ANSWERED, USED_COST),
    ]
    assert 0.375 <= waits[0] <= 0.5
    assert 0.75 <= waits[1] <= 1.0


def test_the_attempts_end_after_the_retries(waits: list[float]) -> None:
    meter, provider = FakeMeter(), FakeProvider([failed(500) for _ in range(5)])

    result = ask(ChatModels((haiku(provider),), choices=(HAIKU,), max_retries=2, meter=meter))

    assert result.reason == FAILED
    assert len(provider.requests) == len(meter.settled) == 3


def test_a_refused_key_is_not_retried_and_costs_nothing(waits: list[float]) -> None:
    meter, provider = FakeMeter(), FakeProvider([failed(401)])

    result = ask(ChatModels((haiku(provider),), choices=(HAIKU,), max_retries=2, meter=meter))

    assert result.reason == REFUSED_KEY
    assert meter.outcomes == [(Outcome.REJECTED, Decimal(0))]


def test_a_local_model_is_never_retried_and_an_unknown_price_is_said() -> None:
    meter = FakeMeter()
    models = (FakeChatModel(error=server_error()), FakeChatModel(answer=Greeting(text="hi")))

    ask(ChatModels(models, choices=(LOCAL, OTHER), max_retries=2, meter=meter))

    assert [(call.provider, call.most) for call in meter.announced] == [
        ("ollama", Decimal(0)),
        ("openai", None),
    ]


def test_a_refused_call_is_not_made_and_its_reason_reaches_the_notice() -> None:
    meter, provider = FakeMeter(refuse=frozenset({"anthropic"})), FakeProvider([])

    result = ask(ChatModels((haiku(provider),), choices=(HAIKU,), max_retries=2, meter=meter))

    assert (result.value, result.reason) == ("fixed", LIMIT_REACHED)
    assert result.failure is not None and not result.failure.final
    assert provider.requests == []
    assert meter.settled == []


def test_after_a_refusal_the_next_model_may_answer() -> None:
    meter = FakeMeter(refuse=frozenset({"anthropic"}))
    models = (FakeChatModel(), FakeChatModel(answer=Greeting(text="local")))

    result = ask(ChatModels(models, choices=(HAIKU, LOCAL), meter=meter))

    assert result.value == "local"


def test_a_call_cut_by_the_deadline_is_settled_at_its_maximum() -> None:
    meter = FakeMeter()

    async def slow_call() -> None:
        call = PaidCall("k", "p", "m", Decimal(1))
        async with overall_deadline(0.01), within_deadline(), metered(meter, call):
            await asyncio.sleep(5)

    with pytest.raises(TimeoutError):
        asyncio.run(slow_call())

    assert meter.outcomes == [(Outcome.UNCERTAIN, Decimal(1))]


@pytest.mark.parametrize(("cancellations", "settled_first"), [(1, True), (2, False)])
def test_a_cancellation_while_settling_never_stops_it(
    cancellations: int, settled_first: bool
) -> None:
    """One cancellation waits for the meter; a second one does not, but the meter ends."""
    meter = FakeMeter()

    async def cancelled_while_settling() -> bool:
        started, finish = asyncio.Event(), asyncio.Event()

        class SlowMeter(LogMeter):
            async def after(self, call: PaidCall, outcome: Outcome, cost: Decimal | None) -> None:
                started.set()
                await finish.wait()
                await meter.after(call, outcome, cost)

        async def call() -> None:
            async with metered(SlowMeter(), PaidCall("k", "p", "m", Decimal(1))):
                pass

        task = asyncio.create_task(call())
        await started.wait()
        for _ in range(cancellations):
            task.cancel()
            await asyncio.sleep(0.01)
        returned_early = task.done()
        finish.set()
        with pytest.raises(asyncio.CancelledError):
            await task
        await asyncio.sleep(0.01)
        return not returned_early

    assert asyncio.run(cancelled_while_settling()) is settled_first
    assert meter.outcomes == [(Outcome.ANSWERED, Decimal(1))]


def test_a_meter_that_fails_after_the_call_does_not_lose_the_answer(
    caplog: pytest.LogCaptureFixture,
) -> None:
    class BrokenMeter(LogMeter):
        async def after(self, call: PaidCall, outcome: Outcome, cost: Decimal | None) -> None:
            raise RuntimeError("secret detail")

    model = FakeChatModel(answer=Greeting(text="hi"))

    assert ask(ChatModels((model,), choices=(HAIKU,), meter=BrokenMeter())).value == "hi"
    assert "RuntimeError" in caplog.text
    assert "secret detail" not in caplog.text


def test_a_meter_that_fails_before_the_call_stops_it() -> None:
    class BrokenMeter(LogMeter):
        async def before(self, call: PaidCall) -> None:
            raise RuntimeError

    provider = FakeProvider([])

    result = ask(ChatModels((haiku(provider),), choices=(HAIKU,), meter=BrokenMeter()))

    assert result.reason == FAILED
    assert provider.requests == []


def test_the_log_holds_numbers_and_no_text(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.INFO, logger="app")
    provider = FakeProvider([anthropic_answer({"text": "private answer"}, usage=USED)])

    ask(ChatModels((haiku(provider),), choices=(HAIKU,)))

    assert "greet (anthropic:claude-haiku-5-5) answered: cost 0.000164 USD" in caplog.text
    assert "Ada" not in caplog.text
    assert "private answer" not in caplog.text


@pytest.mark.parametrize(
    ("headers", "status", "delay"),
    [
        ({"retry-after": "3"}, 429, 3.0),
        ({"retry-after-ms": "250", "retry-after": "3"}, 429, 0.25),
        ({"retry-after": "500"}, 429, None),
        ({"x-should-retry": "false"}, 500, None),
        ({"x-should-retry": "true", "retry-after": "1"}, 400, 1.0),
        ({"retry-after": "1"}, 400, None),
    ],
)
def test_a_retry_follows_what_the_provider_asks(
    headers: dict[str, str], status: int, delay: float | None
) -> None:
    error = httpx2.HTTPStatusError(
        "no",
        request=httpx2.Request("POST", "https://provider.invalid"),
        response=httpx2.Response(status, headers=headers),
    )
    error.status_code = status  # pyright: ignore[reportAttributeAccessIssue]

    assert retry_delay(error, 0) == delay


def google_error(kind: type[ClientError | ServerError], status: int) -> Exception:
    """What LangChain raises for an error of the Google SDK."""
    try:
        if kind is ServerError:
            _handle_server_error(ServerError(status, {}))
        else:
            _handle_client_error(ClientError(status, {}), {})
    except Exception as error:
        return error
    raise AssertionError


@pytest.mark.parametrize(
    ("error", "retried"),
    [
        (google_error(ServerError, 503), True),
        (google_error(ClientError, 429), True),
        (google_error(ClientError, 403), False),
        (httpx.ReadTimeout("slow"), True),
        (ValueError("a bug"), False),
    ],
)
def test_the_errors_of_the_google_client_follow_the_same_rules(
    error: Exception, retried: bool
) -> None:
    assert (retry_delay(error, 0) is not None) is retried


# --- Tavily ---

PAGE = {"url": "https://example.com/a", "title": "A", "content": "…", "score": 0.9}
CREDIT = Decimal("0.008")


def tavily_answers(monkeypatch: pytest.MonkeyPatch, response: object) -> list[dict[str, Any]]:
    """Every Tavily API call answers with `response`, or raises it; returns what was sent."""
    sent: list[dict[str, Any]] = []

    async def raw_results_async(self: object, **kwargs: Any) -> object:
        sent.append(kwargs)
        if isinstance(response, Exception):
            raise response
        return response

    for wrapper in (TavilySearchAPIWrapper, TavilyExtractAPIWrapper):
        monkeypatch.setattr(wrapper, "raw_results_async", raw_results_async)
    return sent


TAVILY_CALLS: dict[str, tuple[Callable[..., Any], object]] = {
    "find_resources": (build_resource_search, "learn FastAPI"),
    "search_posts": (build_market_search, PostSearch("Python", ("lever.co",))),
    "read_link": (build_link_reader, "https://example.com/a"),
}


def call_tavily(kind: str, meter: FakeMeter) -> object:
    build, argument = TAVILY_CALLS[kind]
    call = build(isolated_settings(tavily_api_key=SecretStr("test-key")), meter)

    async def run() -> object:
        return await call(argument)

    return asyncio.run(run())


@pytest.mark.parametrize("kind", TAVILY_CALLS)
@pytest.mark.parametrize(
    ("usage", "cost"), [({"credits": 1}, CREDIT), ({"credits": 0}, Decimal(0)), (None, CREDIT)]
)
def test_a_tavily_call_is_metered_with_the_credits_it_reports(
    monkeypatch: pytest.MonkeyPatch, kind: str, usage: object, cost: Decimal
) -> None:
    sent = tavily_answers(
        monkeypatch, {"results": [PAGE], "failed_results": []} | ({"usage": usage} if usage else {})
    )
    meter = FakeMeter()

    call_tavily(kind, meter)

    [call] = meter.announced
    assert (call.kind, call.provider, call.most) == (kind, "tavily", CREDIT)
    assert meter.outcomes == [(Outcome.ANSWERED, cost)]
    assert sent[0]["include_usage"] is True


@pytest.mark.parametrize("kind", ["find_resources", "read_link"])
@pytest.mark.parametrize(
    ("message", "outcome", "cost"),
    [
        ("Error 401: Unauthorized", Outcome.REJECTED, Decimal(0)),
        ("Error 432: Plan limit", Outcome.REJECTED, Decimal(0)),
        ("Error 500: Server error", Outcome.UNCERTAIN, CREDIT),
        ("connection lost", Outcome.UNCERTAIN, CREDIT),
    ],
)
def test_a_tavily_error_the_tool_answers_with_is_still_a_failure(
    monkeypatch: pytest.MonkeyPatch, kind: str, message: str, outcome: Outcome, cost: Decimal
) -> None:
    tavily_answers(monkeypatch, Exception(message))
    meter = FakeMeter()

    call_tavily(kind, meter)

    assert meter.outcomes == [(outcome, cost)]


def test_a_market_search_error_is_metered_and_raised(monkeypatch: pytest.MonkeyPatch) -> None:
    tavily_answers(monkeypatch, Exception("Error 429: Too many requests"))
    meter = FakeMeter()

    with pytest.raises(Exception, match="Error 429"):
        call_tavily("search_posts", meter)

    assert meter.outcomes == [(Outcome.REJECTED, Decimal(0))]


@pytest.mark.parametrize(("kind", "cost"), [("find_resources", CREDIT), ("read_link", Decimal(0))])
def test_a_search_without_results_is_paid_and_a_page_not_read_is_free(
    monkeypatch: pytest.MonkeyPatch, kind: str, cost: Decimal
) -> None:
    tavily_answers(monkeypatch, {"results": [], "failed_results": []})
    meter = FakeMeter()

    call_tavily(kind, meter)

    assert meter.outcomes == [(Outcome.ANSWERED, cost)]


def refused_searches() -> Sequence[Any]:
    settings = isolated_settings(tavily_api_key=SecretStr("test-key"))
    meter = FakeMeter(refuse=frozenset({"tavily"}))
    return build_resource_search(settings, meter), build_market_search(settings, meter)


def test_a_refused_search_is_not_made_and_its_reason_reaches_the_notice(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sent = tavily_answers(monkeypatch, {"results": [PAGE]})
    resources, posts = refused_searches()
    path = PathBrief(
        goal_text="g",
        goal_type=GoalType.ROLE,
        preferred_format=LearningFormat.VIDEO,
        to_search=(StepBrief(1, "Python", None, Level.BEGINNER),),
    )
    brief = MarketBrief("Backend", None, None, 1, {})

    enriched = asyncio.run(enrich_path(path, EnricherContext(ChatModels(()), resources)))
    market = asyncio.run(check_market(brief, MarketContext(posts), TODAY))

    assert enriched.value.search_reasons == (LIMIT_REACHED,)
    assert enriched.value.no_resources == frozenset()  # searched again later
    assert market.reason == LIMIT_REACHED
    assert sent == []


def test_a_timeout_of_the_provider_is_reported_as_one(waits: list[float]) -> None:
    provider = FakeProvider([httpx2.ReadTimeout("slow")])

    assert ask(ChatModels((haiku(provider),), choices=(HAIKU,))).reason == TIMED_OUT
