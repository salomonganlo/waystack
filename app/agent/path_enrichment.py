"""The path enricher graph (LangGraph): a stored path version → AI step text, found
resources and a re-plan summary.

    START ─┬─▶ write_step_text ───▶ END
           ├─▶ find_resources ────▶ END
           └─▶ summarize_changes ─▶ END

The three nodes run in parallel and fail independently. `write_step_text` asks the chat
model, with structured output, for the text of each step not yet written, one call per
step, at most `MAX_STEP_TEXTS_AT_ONCE` at a time (#184: one call for every step outran
the deadline); a step whose call fails keeps its template text, and the others keep their
AI text. `find_resources` runs one Tavily Search per step not yet searched,
at most `MAX_SEARCHES_AT_ONCE` at a time; a step whose search fails keeps its
fallback doc link. `summarize_changes` asks for a 1 to 3 sentence "what changed and why"
for a re-plan; on failure the plain diff shows alone.

Only an unusable answer, or no Tavily key, is final: asking again would give the same.
Any other failure (no model, timeout, provider error, bad key) leaves the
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
    StepText,
    WrittenText,
    found_resources,
    validated_step_text,
    validated_summary,
)
from app.domain.evidence import (
    FOLLOW_UP_ANSWERS,
    GOAL,
    PATH_CHANGES,
    PATH_STEPS,
    PROFILE,
    profile_block,
    untrusted,
    untrusted_note,
)
from app.domain.follow_ups import FollowUpAnswer, answers_block
from app.domain.profile import GoalType, LearningFormat, Level, RatedSkill
from app.domain.resources import Resource
from app.llm.deadline import DEFAULT_DEADLINE_SECONDS, overall_deadline, within_deadline
from app.llm.factory import ChatModels
from app.llm.failures import SEARCH_UNAVAILABLE, AIFailure, AIResult, why_search_failed
from app.llm.tavily import SearchResources

logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class EnricherContext:
    """What the enricher's nodes may use; the same for every run of one app."""

    chat_models: ChatModels
    search: SearchResources | None = None  # None without a Tavily key
    search_timeout_seconds: float = 5.0
    deadline_seconds: float = DEFAULT_DEADLINE_SECONDS  # most one request waits for AI

    @property
    def may_cost(self) -> bool:
        """An attempt can reach a paid service: a chat model or a search key is configured.
        The outage switch stands in for a provider that fails, so it counts as one."""
        return bool(self.chat_models.models) or self.chat_models.outage or self.search is not None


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
    profile: tuple[RatedSkill, ...] = ()
    follow_up_answers: tuple[FollowUpAnswer, ...] = ()
    to_write: tuple[StepBrief, ...] = ()
    to_search: tuple[StepBrief, ...] = ()
    changes: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class Enrichment:
    """What the AI added: text and resources by step id (only for the steps it wrote or
    found), and the summary (None without a re-plan or on failure).

    `text_failures` say why each step whose call failed kept its template text, and
    `summary_failure` why the summary fell back (each `final` for a malformed answer, not a
    skipped tool call); `no_resources` are the steps whose search found no usable link,
    and `search_reasons` say why searches failed, each once.
    """

    texts: Mapping[int, WrittenText] = field(default_factory=dict[int, WrittenText])
    text_failures: Mapping[int, AIFailure] = field(default_factory=dict[int, AIFailure])
    resources: Mapping[int, tuple[Resource, ...]] = field(
        default_factory=dict[int, tuple[Resource, ...]]
    )
    no_resources: frozenset[int] = frozenset()
    search_reasons: tuple[str, ...] = ()
    summary: str | None = None
    summary_failure: AIFailure | None = None

    @property
    def text_reasons(self) -> tuple[str, ...]:
        """Why steps kept their template text, each reason once."""
        return tuple(dict.fromkeys(failure.reason for failure in self.text_failures.values()))

    @property
    def failures(self) -> tuple[str, ...]:
        """Each reason a part fell back for, once: the step text, the search, the summary."""
        summary = self.summary_failure and self.summary_failure.reason
        found = (*self.text_reasons, *self.search_reasons, summary)
        return tuple(dict.fromkeys(reason for reason in found if reason))


class EnrichUpdate(TypedDict, total=False):
    """What the nodes write; each node its own keys, so they can run in parallel."""

    texts: dict[int, WrittenText]
    text_failures: dict[int, AIFailure]
    resources: dict[int, tuple[Resource, ...]]
    no_resources: frozenset[int]
    search_reasons: tuple[str, ...]
    summary: str | None
    summary_failure: AIFailure | None


class EnrichState(EnrichUpdate):
    path: Required[PathBrief]


STEP_TEXT_PROMPT = ChatPromptTemplate.from_messages(
    [
        (
            "system",
            "You write the text of one step of a developer's learning path. The step, its"
            " place in the path and its levels are fixed. Write a learning objective (what"
            " the developer will be able to do), a checkpoint (one small hands-on task that"
            " proves the step is done), why now (one short sentence on why the step comes at"
            " this point of the path) and an AI tip (one short tip for using their own AI"
            " assistant to learn this step rather than skip it). Say in the checkpoint that"
            f" AI help is allowed. Each text at most {MAX_STEP_TEXT} characters."
            " Fit the text to the developer's goal, skills and preferred format. "
            + untrusted_note(GOAL, PROFILE, FOLLOW_UP_ANSWERS, PATH_STEPS),
        ),
        (
            "human",
            "Goal type: {goal_type}\nGoal: {goal_text}\nPreferred format: {preferred_format}\n"
            "Current skills:\n{profile}\n{follow_up_answers}"
            "Step (id: skill, current level → target level):\n{step}",
        ),
    ]
)

SUMMARY_PROMPT = ChatPromptTemplate.from_messages(
    [
        (
            "system",
            "A developer's learning path was just re-planned. From its path diff, explain"
            " in 1 to 3 short sentences what changed and why, speaking to the developer."
            " Mention only changes listed in the diff. " + untrusted_note(GOAL, PATH_CHANGES),
        ),
        ("human", "Goal: {goal_text}\nPath diff:\n{changes}"),
    ]
)

MAX_SEARCHES_AT_ONCE = 4
MAX_STEP_TEXTS_AT_ONCE = 10

FORMAT_QUERY = {
    LearningFormat.VIDEO: "video course",
    LearningFormat.READING: "official documentation guide",
    LearningFormat.HANDS_ON: "hands-on tutorial",
}


def step_text_input(path: PathBrief, step: StepBrief) -> dict[str, str]:
    """The variables of the step-text prompt of `step`. Follow-up answers get their block
    only when there are some, so a roadmap without them is asked exactly as before."""
    answers = (
        f"Follow-up answers:\n{answers_block(path.follow_up_answers)}\n"
        if path.follow_up_answers
        else ""
    )
    return {
        "goal_type": path.goal_type.value,
        "goal_text": untrusted(GOAL, path.goal_text),
        "preferred_format": path.preferred_format.value,
        "profile": profile_block(path.profile),
        "follow_up_answers": answers,
        "step": untrusted(
            PATH_STEPS,
            f"{step.step_id}: {step.skill}, {_level(step.current_level)} → {step.target_level}",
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


async def write_step_text(state: EnrichState, runtime: Runtime[EnricherContext]) -> EnrichUpdate:
    """The LLM node: the text of each step to write, one call per step side by side; a
    step whose call fails keeps its template text, and its failure is kept."""
    path, context = state["path"], runtime.context
    at_once = asyncio.Semaphore(MAX_STEP_TEXTS_AT_ONCE)

    async def write(step: StepBrief) -> AIResult[WrittenText | None]:
        async with at_once:
            return await context.chat_models.ask(
                "write_step_text",
                STEP_TEXT_PROMPT,
                StepText,
                step_text_input(path, step),
                validate=validated_step_text,
                fallback=None,
            )

    results = await asyncio.gather(*map(write, path.to_write))
    by_step = dict(zip((step.step_id for step in path.to_write), results, strict=True))
    return {
        "texts": {step_id: text for step_id, r in by_step.items() if (text := r.value)},
        "text_failures": {step_id: r.failure for step_id, r in by_step.items() if r.failure},
    }


async def find_resources(state: EnrichState, runtime: Runtime[EnricherContext]) -> EnrichUpdate:
    """The Tavily node: resources for every step to search; a step whose search fails
    keeps its fallback, and any failure is "search unavailable". No Tavily key is a
    setting, not a failure: the fallback doc links for good, and no notice (#193)."""
    path, context = state["path"], runtime.context
    if not path.to_search:
        return {"resources": {}, "search_reasons": ()}
    search = context.search
    if search is None:  # no Tavily key: configuration, so the fallback doc links for good
        return {
            "resources": {},
            "no_resources": frozenset(step.step_id for step in path.to_search),
            "search_reasons": (),
        }
    at_once = asyncio.Semaphore(MAX_SEARCHES_AT_ONCE)
    reasons: list[str] = []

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
            reasons.append(SEARCH_UNAVAILABLE)
            return ()
        except Exception as error:  # failed this time: the fallback doc links, for now
            # The class name only: Tavily's message may quote the request.
            logger.warning("Resource search fell back (%s)", type(error).__name__)
            reasons.append(why_search_failed(error))
            return None

    found = await asyncio.gather(*map(resources_for, path.to_search))
    by_step = dict(zip((step.step_id for step in path.to_search), found, strict=True))
    resources = {step_id: links for step_id, links in by_step.items() if links}
    return {
        "resources": resources,
        "no_resources": frozenset(step_id for step_id, links in by_step.items() if links == ()),
        "search_reasons": tuple(dict.fromkeys(reasons)),
    }


async def summarize_changes(state: EnrichState, runtime: Runtime[EnricherContext]) -> EnrichUpdate:
    """The LLM node: what a re-plan changed and why, or the failure (plain diff)."""
    path, context = state["path"], runtime.context
    if not path.changes:
        return {"summary": None, "summary_failure": None}
    result = await context.chat_models.ask(
        "summarize_changes",
        SUMMARY_PROMPT,
        ChangeSummary,
        {
            "goal_text": untrusted(GOAL, path.goal_text),
            "changes": untrusted(PATH_CHANGES, "\n".join(path.changes)),
        },
        validate=validated_summary,
        fallback=None,
    )
    return {"summary": result.value, "summary_failure": result.failure}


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
    enrichment = Enrichment(
        texts=state.get("texts", {}),
        text_failures=state.get("text_failures", {}),
        resources=state.get("resources", {}),
        no_resources=state.get("no_resources", frozenset()),
        search_reasons=state.get("search_reasons", ()),
        summary=state.get("summary"),
        summary_failure=state.get("summary_failure"),
    )
    failures = enrichment.failures
    return AIResult(enrichment, AIFailure("; ".join(failures), final=False) if failures else None)
