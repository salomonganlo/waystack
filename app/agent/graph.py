"""The planner graph (LangGraph): a free-text goal → target skills.

    interpret_goal ──(AI answered)──────────────▶ END
         └────────(AI failed)──▶ match_template ─▶ END

`interpret_goal` asks the chat model, with structured output, for skill-graph ids and
custom skill names with target levels, and checks them against the graph. Any failure
(outage switch, no model, timeout, provider error, bad key, unusable answer) sends the
goal to `match_template`, the deterministic fallback: the closest goal template by
keyword, or none when no keyword matches.
"""

# LangGraph ships no type stubs and leaves a cache-policy generic unknown.
# pyright: reportMissingTypeStubs=false, reportUnknownMemberType=false

import logging
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Required, TypedDict

from langchain_core.prompts import ChatPromptTemplate
from langgraph.graph import END, START, StateGraph
from langgraph.runtime import Runtime

from app.domain.follow_ups import FollowUpAnswer, answers_context
from app.domain.gap import TargetSkill
from app.domain.goal_interpretation import (
    MAX_TARGETS,
    GoalInterpretation,
    GoalTarget,
    validated_targets,
)
from app.domain.goal_templates import GoalTemplate, closest_template
from app.domain.profile import GoalType, Level
from app.domain.skill_graph import SkillGraph
from app.llm.deadline import DEFAULT_DEADLINE_SECONDS, overall_deadline
from app.llm.factory import ChatModels
from app.llm.failures import AIOutage, AIResult, failure_reason

logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class PlannerContext:
    """What the planner's nodes may use; the same for every run of one app."""

    chat_models: ChatModels
    skill_graph: SkillGraph
    goal_templates: Mapping[str, GoalTemplate]
    ai_outage: bool = False
    deadline_seconds: float = DEFAULT_DEADLINE_SECONDS  # most one request waits for AI


@dataclass(frozen=True, slots=True)
class GoalPlan:
    """The target skills for a goal, and the template they came from (on fallback)."""

    targets: tuple[GoalTarget, ...]
    template: GoalTemplate | None = None


class GoalUpdate(TypedDict, total=False):
    """What the nodes write: the plan, and whether the AI made it."""

    plan: GoalPlan | None
    ai_available: bool
    ai_unavailable_reason: str | None


class GoalState(GoalUpdate):
    goal_text: Required[str]
    goal_type: Required[GoalType]
    follow_up_answers: Required[tuple[FollowUpAnswer, ...]]


GOAL_PROMPT = ChatPromptTemplate.from_messages(
    [
        (
            "system",
            "You turn a developer's goal into the target skills they need to reach it.\n"
            "Answer only with skills from this skill graph, by id, each with a target level"
            " (Beginner, Intermediate, Advanced or Expert) and a priority (1 = learn"
            " first). Use custom_skill only for a skill that is clearly not in the graph."
            f" Give at most {MAX_TARGETS} skills; leave out their parent skills, they are"
            " added for you.\nSkill graph (id: name):\n{skills}",
        ),
        (
            "human",
            "Goal type: {goal_type}\nGoal: {goal_text}\nFollow-up answers:\n{follow_up_answers}",
        ),
    ]
)


async def interpret_goal(state: GoalState, runtime: Runtime[PlannerContext]) -> GoalUpdate:
    """The LLM node: the goal's targets from the chat model, or the reason it failed."""
    context = runtime.context
    try:
        if context.ai_outage:
            raise AIOutage
        chain = GOAL_PROMPT | context.chat_models.structured(
            GoalInterpretation, node="interpret_goal"
        )
        answer = await chain.ainvoke(
            {
                "skills": "\n".join(f"{skill.id}: {skill.name}" for skill in context.skill_graph),
                "goal_type": state["goal_type"].value,
                "goal_text": state["goal_text"],
                "follow_up_answers": answers_context(state["follow_up_answers"]),
            }
        )
        targets = validated_targets(answer, context.skill_graph)
    except Exception as error:  # every failure has the same fallback
        reason = failure_reason(error)
        # The class name only: a provider's message may quote the request or the key.
        logger.warning("Goal interpretation fell back (%s): %s", type(error).__name__, reason)
        await context.chat_models.record_outcome("interpret_goal", reason)
        return {"ai_available": False, "ai_unavailable_reason": reason}
    await context.chat_models.record_outcome("interpret_goal", None)
    return {"plan": GoalPlan(targets), "ai_available": True, "ai_unavailable_reason": None}


def match_template(state: GoalState, runtime: Runtime[PlannerContext]) -> GoalUpdate:
    """The fallback node: the closest goal template by keyword, or no plan at all."""
    template = closest_template(state["goal_text"], runtime.context.goal_templates.values())
    if template is None:
        return {"plan": None}
    return {"plan": GoalPlan(tuple(map(_goal_target, template.targets)), template)}


def _goal_target(target: TargetSkill) -> GoalTarget:
    assert isinstance(target.skill_id, int)  # goal templates name graph skills only
    return GoalTarget(target.skill_id, Level(target.level), target.priority)


def _ai_answered(state: GoalState) -> bool:
    return state.get("ai_available", False)


_builder = StateGraph(GoalState, context_schema=PlannerContext)
_builder.add_node("interpret_goal", interpret_goal)
_builder.add_node("match_template", match_template)
_builder.add_edge(START, "interpret_goal")
_builder.add_conditional_edges(
    "interpret_goal", _ai_answered, path_map={True: END, False: "match_template"}
)
_builder.add_edge("match_template", END)
planner = _builder.compile()


async def plan_goal(
    goal_text: str,
    goal_type: GoalType,
    context: PlannerContext,
    follow_up_answers: tuple[FollowUpAnswer, ...] = (),
) -> AIResult[GoalPlan | None]:
    """The target skills for a free-text goal, with the developer's follow-up answers as
    context; `value` is None when nothing matched."""
    async with (
        overall_deadline(context.deadline_seconds),
        context.chat_models.tracing_scope(),
    ):
        state = await planner.ainvoke(
            {
                "goal_text": goal_text,
                "goal_type": goal_type,
                "follow_up_answers": follow_up_answers,
            },
            context=context,
        )
    return AIResult(state["plan"], state["ai_available"], reason=state.get("ai_unavailable_reason"))
