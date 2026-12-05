"""The path enricher graph (LangGraph): a stored path version → AI step text, found
resources and a re-plan summary.

    START ─┬─▶ write_step_text ───▶ END
           ├─▶ find_resources ────▶ END
           └─▶ summarize_changes ─▶ END

The three nodes run in parallel and fail independently. `write_step_text` asks the chat
model, with structured output, for the text of every step not yet written, in one call;
an answer without exactly one entry per step id is a failure, and all those steps keep
their template text. `find_resources` runs one Tavily Search per step not yet searched,
at most `MAX_SEARCHES_AT_ONCE` at a time; a step whose search fails keeps its
fallback doc link. `summarize_changes` asks for a 1 to 3 sentence "what changed and why"
for a re-plan; on failure the plain diff shows alone.

Only an unusable answer, or no Tavily key, is final: asking again would give the same.
Any other failure (outage switch, no model, timeout, provider error, bad key) leaves the
part to a later attempt.

Order, membership and levels are not the enricher's to change: it only ever answers with
text and links keyed by the step ids it was given.
"""

# LangGraph ships no type stubs and leaves a cache-policy generic unknown.
# pyright: reportMissingTypeStubs=false, reportUnknownMemberType=false

import asyncio
import logging
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Required, TypedDict

from langchain_core.prompts import ChatPromptTemplate
from langgraph.graph import END, START, StateGraph
from langgraph.runtime import Runtime

from app.domain.enrichment import (
    MAX_STEP_TEXT,
    ChangeSummary,
    InvalidEnrichment,
    StepTexts,
    WrittenText,
    found_resources,
    validated_step_texts,
    validated_summary,
)
from app.domain.follow_ups import FollowUpAnswer, answers_context
from app.domain.profile import GoalType, LearningFormat, Level
from app.domain.resources import Resource
from app.llm.deadline import DEFAULT_DEADLINE_SECONDS, overall_deadline, within_deadline
from app.llm.factory import ChatModels, NoStructuredAnswer
from app.llm.failures import (
    SEARCH_UNAVAILABLE,
    UNUSABLE_ANSWER,
    AIOutage,
    AIResult,
    failure_reason,
)
from app.llm.tavily import SearchResources

logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class EnricherContext:
    """What the enricher's nodes may use; the same for every run of one app."""

    chat_models: ChatModels
    search: SearchResources | None = None  # None without a Tavily key
    ai_outage: bool = False
    search_timeout_seconds: float = 5.0
    deadline_seconds: float = DEFAULT_DEADLINE_SECONDS  # most one request waits for AI


@dataclass(frozen=True, slots=True)
class StepBrief:
    """A step as the enricher sees it: its id (its position) and what it closes."""

    step_id: int
    skill: str
    current_level: Level | None
    target_level: Level


@dataclass(frozen=True, slots=True)
class PathBrief:
    """What the enricher needs of a path version, as plain data.

    `changes` are the path diff's lines in words: empty for version 1, so no summary.
    """

    goal_text: str
    goal_type: GoalType
    preferred_format: LearningFormat
    profile: tuple[tuple[str, Level], ...] = ()  # (skill, level) of the skill profile
    follow_up_answers: tuple[FollowUpAnswer, ...] = ()
    to_write: tuple[StepBrief, ...] = ()
    to_search: tuple[StepBrief, ...] = ()
    changes: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class Enrichment:
    """What the AI added: text and resources by step id (only for the steps it wrote or
    found), and the summary (None without a re-plan or on failure).

    `text_final` and `summary_final` say the part fell back for good (a malformed
    answer, not a skipped tool call); `no_resources` are the steps whose search found no
    usable link. `failures` name each part that fell back, for the AI unavailable notice.
    """

    texts: Mapping[int, WrittenText] = field(default_factory=dict[int, WrittenText])
    text_final: bool = False
    resources: Mapping[int, tuple[Resource, ...]] = field(
        default_factory=dict[int, tuple[Resource, ...]]
    )
    no_resources: frozenset[int] = frozenset()
    summary: str | None = None
    summary_final: bool = False
    failures: tuple[str, ...] = ()


class EnrichUpdate(TypedDict, total=False):
    """What the nodes write; each node its own keys, so they can run in parallel."""

    texts: dict[int, WrittenText]
    text_failure: str | None
    text_final: bool
    resources: dict[int, tuple[Resource, ...]]
    no_resources: frozenset[int]
    search_failure: str | None
    summary: str | None
    summary_failure: str | None
    summary_final: bool


class EnrichState(EnrichUpdate):
    path: Required[PathBrief]


STEP_TEXT_PROMPT = ChatPromptTemplate.from_messages(
    [
        (
            "system",
            "You write the text of the steps of a developer's learning path. The steps,"
            " their order and their levels are fixed. For each step id given, write a"
            " learning objective (what the developer will be able to do), a checkpoint"
            " (one small hands-on task that proves the step is done) and why now (one"
            " short sentence on why the step comes at this point of the path). Answer with"
            f" exactly one entry per step id, each text at most {MAX_STEP_TEXT} characters."
            " Fit the text to the developer's goal, skills and preferred format.",
        ),
        (
            "human",
            "Goal type: {goal_type}\nGoal: {goal_text}\nPreferred format: {preferred_format}\n"
            "Current skills:\n{profile}\n{follow_up_answers}"
            "Steps (id: skill, current level → target level):\n{steps}",
        ),
    ]
)

SUMMARY_PROMPT = ChatPromptTemplate.from_messages(
    [
        (
            "system",
            "A developer's learning path was just re-planned. From its path diff, explain"
            " in 1 to 3 short sentences what changed and why, speaking to the developer."
            " Mention only changes listed in the diff.",
        ),
        ("human", "Goal: {goal_text}\nPath diff:\n{changes}"),
    ]
)

MAX_SEARCHES_AT_ONCE = 4

FORMAT_QUERY = {
    LearningFormat.VIDEO: "video course",
    LearningFormat.READING: "official documentation guide",
    LearningFormat.HANDS_ON: "hands-on tutorial",
}


def step_text_input(path: PathBrief) -> dict[str, str]:
    """The step-text prompt's variables. Follow-up answers get their block only when there
    are some, so a roadmap without them is asked exactly as before."""
    answers = (
        f"Follow-up answers:\n{answers_context(path.follow_up_answers)}\n"
        if path.follow_up_answers
        else ""
    )
    return {
        "goal_type": path.goal_type.value,
        "goal_text": path.goal_text,
        "preferred_format": path.preferred_format.value,
        "profile": "\n".join(f"- {skill}: {level.value}" for skill, level in path.profile)
        or "none",
        "follow_up_answers": answers,
        "steps": "\n".join(
            f"{step.step_id}: {step.skill}, {_level(step.current_level)} → {step.target_level}"
            for step in path.to_write
        ),
    }


def _level(level: Level | None) -> str:
    return "none" if level is None else level.value


def search_query(step: StepBrief, preferred_format: LearningFormat) -> str:
    """The Tavily query for a step's resources, in the developer's preferred format."""
    return (
        f"{step.skill} {step.target_level.value.lower()} {FORMAT_QUERY[preferred_format]}"
        " (official docs or a well-known tutorial)"
    )


def is_final(error: Exception) -> bool:
    """Whether the fallback is kept for good: a malformed answer will not improve, but a
    skipped tool call (no answer at all) is as transient as a timeout."""
    return failure_reason(error) == UNUSABLE_ANSWER and not isinstance(error, NoStructuredAnswer)


async def write_step_text(state: EnrichState, runtime: Runtime[EnricherContext]) -> EnrichUpdate:
    """The LLM node: the text of every step to write, in one call, or the failure."""
    path, context = state["path"], runtime.context
    if not path.to_write:
        return {"texts": {}, "text_failure": None}
    try:
        if context.ai_outage:
            raise AIOutage
        chain = STEP_TEXT_PROMPT | context.chat_models.structured(StepTexts, node="write_step_text")
        answer = await chain.ainvoke(step_text_input(path))
        texts = validated_step_texts(answer, [step.step_id for step in path.to_write])
    except Exception as error:  # every failure has the same fallback: template text
        reason = failure_reason(error)
        # The class name only: a provider's message may quote the request or the key.
        logger.warning("Step text fell back (%s): %s", type(error).__name__, reason)
        await context.chat_models.record_outcome("write_step_text", reason)
        return {"texts": {}, "text_failure": reason, "text_final": is_final(error)}
    await context.chat_models.record_outcome("write_step_text", None)
    return {"texts": texts, "text_failure": None}


async def find_resources(state: EnrichState, runtime: Runtime[EnricherContext]) -> EnrichUpdate:
    """The Tavily node: resources for every step to search; a step whose search fails
    keeps its fallback, and any failure is "search unavailable"."""
    path, context = state["path"], runtime.context
    if not path.to_search:
        return {"resources": {}, "search_failure": None}
    if context.ai_outage:  # switched off for now: no call
        return {"resources": {}, "search_failure": SEARCH_UNAVAILABLE}
    search = context.search
    if search is None:  # no Tavily key: configuration, so the fallback doc links for good
        return {
            "resources": {},
            "no_resources": frozenset(step.step_id for step in path.to_search),
            "search_failure": SEARCH_UNAVAILABLE,
        }
    at_once = asyncio.Semaphore(MAX_SEARCHES_AT_ONCE)

    async def resources_for(step: StepBrief) -> tuple[Resource, ...] | None:
        """The step's resources; none when no link was usable, None when it failed."""
        try:
            # The wait for a turn counts against the deadline, the search against its timeout.
            async with (
                within_deadline(),
                at_once,
                within_deadline(context.search_timeout_seconds),
            ):
                response = await search(search_query(step, path.preferred_format))
            return found_resources(response)
        except InvalidEnrichment:  # answered, without a usable link: for good
            logger.warning("Resource search found no usable link")
            return ()
        except Exception as error:  # failed this time: the fallback doc links, for now
            # The class name only: Tavily's message may quote the request.
            logger.warning("Resource search fell back (%s)", type(error).__name__)
            return None

    found = await asyncio.gather(*map(resources_for, path.to_search))
    by_step = dict(zip((step.step_id for step in path.to_search), found, strict=True))
    resources = {step_id: links for step_id, links in by_step.items() if links}
    failed = len(resources) < len(path.to_search)
    return {
        "resources": resources,
        "no_resources": frozenset(step_id for step_id, links in by_step.items() if links == ()),
        "search_failure": SEARCH_UNAVAILABLE if failed else None,
    }


async def summarize_changes(state: EnrichState, runtime: Runtime[EnricherContext]) -> EnrichUpdate:
    """The LLM node: what a re-plan changed and why, or the failure (plain diff)."""
    path, context = state["path"], runtime.context
    if not path.changes:
        return {"summary": None, "summary_failure": None}
    try:
        if context.ai_outage:
            raise AIOutage
        chain = SUMMARY_PROMPT | context.chat_models.structured(
            ChangeSummary, node="summarize_changes"
        )
        answer = await chain.ainvoke(
            {"goal_text": path.goal_text, "changes": "\n".join(path.changes)}
        )
        summary = validated_summary(answer)
    except Exception as error:  # every failure has the same fallback: the plain diff
        reason = failure_reason(error)
        logger.warning("Re-plan summary skipped (%s): %s", type(error).__name__, reason)
        await context.chat_models.record_outcome("summarize_changes", reason)
        return {"summary": None, "summary_failure": reason, "summary_final": is_final(error)}
    await context.chat_models.record_outcome("summarize_changes", None)
    return {"summary": summary, "summary_failure": None}


_builder = StateGraph(EnrichState, context_schema=EnricherContext)
_builder.add_node("write_step_text", write_step_text)
_builder.add_node("find_resources", find_resources)
_builder.add_node("summarize_changes", summarize_changes)
for _node in ("write_step_text", "find_resources", "summarize_changes"):
    _builder.add_edge(START, _node)
    _builder.add_edge(_node, END)
enricher = _builder.compile()


async def enrich_path(path: PathBrief, context: EnricherContext) -> AIResult[Enrichment]:
    """The AI additions to a path version; the reason names each part that fell back."""
    async with (
        overall_deadline(context.deadline_seconds),
        context.chat_models.tracing_scope(),
    ):
        state = await enricher.ainvoke({"path": path}, context=context)
    text_failure, summary_failure = state.get("text_failure"), state.get("summary_failure")
    found = (text_failure, state.get("search_failure"), summary_failure)
    failures = tuple(dict.fromkeys(failure for failure in found if failure))
    enrichment = Enrichment(
        texts=state.get("texts", {}),
        text_final=state.get("text_final", False),
        resources=state.get("resources", {}),
        no_resources=state.get("no_resources", frozenset()),
        summary=state.get("summary"),
        summary_final=state.get("summary_final", False),
        failures=failures,
    )
    return AIResult(enrichment, ai_available=not failures, reason="; ".join(failures) or None)
