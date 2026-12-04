"""The evidence reviewer graph (LangGraph): evidence for a step's checkpoint → a review.

    START ─▶ review ─▶ END

`review` asks the chat model, with structured output, for a verdict (done or not yet)
and one hint when not yet. Any failure (outage switch, no model, timeout, provider
error, bad key, unusable answer) gives no verdict: nothing is invented, and the result
carries the reason for the AI unavailable notice.
"""

# LangGraph ships no type stubs and leaves a cache-policy generic unknown.
# pyright: reportMissingTypeStubs=false, reportUnknownMemberType=false

import logging
from dataclasses import dataclass
from typing import Required, TypedDict

from langchain_core.prompts import ChatPromptTemplate
from langgraph.graph import END, START, StateGraph
from langgraph.runtime import Runtime

from app.domain.evidence import MAX_HINT, Review, ReviewAnswer, validated_review
from app.domain.profile import Level
from app.llm.factory import ChatModels
from app.llm.failures import AIOutage, AIResult, failure_reason

logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class ReviewerContext:
    """What the reviewer's nodes may use; the same for every run of one app."""

    chat_models: ChatModels
    ai_outage: bool = False


@dataclass(frozen=True, slots=True)
class Checkpoint:
    """The step the evidence is for: its skill, checkpoint and target level."""

    skill: str
    task: str
    target_level: Level


class ReviewUpdate(TypedDict, total=False):
    review: Review | None
    ai_unavailable_reason: str | None


class ReviewState(ReviewUpdate):
    checkpoint: Required[Checkpoint]
    text: Required[str]


REVIEW_PROMPT = ChatPromptTemplate.from_messages(
    [
        (
            "system",
            "You review a developer's evidence for the checkpoint of one step of their"
            " learning path. Answer done when the evidence shows they completed the"
            " checkpoint at the target level; otherwise not_yet, with exactly one concrete"
            f" hint (at most {MAX_HINT} characters) saying what to do next.\n"
            "Skill: {skill}\nTarget level: {target_level}\nCheckpoint: {checkpoint}",
        ),
        ("human", "My evidence:\n{text}"),
    ]
)


async def review(state: ReviewState, runtime: Runtime[ReviewerContext]) -> ReviewUpdate:
    """The LLM node: a checked review of the evidence, or the reason there is none."""
    context = runtime.context
    checkpoint = state["checkpoint"]
    try:
        if context.ai_outage:
            raise AIOutage
        chain = REVIEW_PROMPT | context.chat_models.structured(ReviewAnswer)
        answer = await chain.ainvoke(
            {
                "skill": checkpoint.skill,
                "target_level": checkpoint.target_level.value,
                "checkpoint": checkpoint.task,
                "text": state["text"],
            }
        )
        checked = validated_review(answer)
    except Exception as error:  # every failure has the same fallback: no verdict
        reason = failure_reason(error)
        # The class name only: a provider's message may quote the request or the key.
        logger.warning("Evidence review skipped (%s): %s", type(error).__name__, reason)
        return {"review": None, "ai_unavailable_reason": reason}
    return {"review": checked, "ai_unavailable_reason": None}


_builder = StateGraph(ReviewState, context_schema=ReviewerContext)
_builder.add_node("review", review)
_builder.add_edge(START, "review")
_builder.add_edge("review", END)
reviewer = _builder.compile()


async def review_evidence(
    checkpoint: Checkpoint, text: str, context: ReviewerContext
) -> AIResult[Review | None]:
    """The review of evidence for `checkpoint`; `value` is None when the AI failed."""
    state = await reviewer.ainvoke({"checkpoint": checkpoint, "text": text}, context=context)
    reason = state.get("ai_unavailable_reason")
    return AIResult(state["review"], ai_available=reason is None, reason=reason)
