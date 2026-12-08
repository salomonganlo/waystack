"""Follow-up questions: up to three questions from the chat model that make a goal precise.

Any failure (outage switch, no model, timeout, provider error, bad key, invalid
questions) gives no generated questions: only the fixed ones are asked, and the result
carries the reason for the AI unavailable notice.
"""

from collections.abc import Sequence

from langchain_core.prompts import ChatPromptTemplate

from app.agent.graph import PlannerContext
from app.domain.evidence import GOAL, PROFILE, untrusted, untrusted_note, untrusted_or
from app.domain.follow_ups import (
    MAX_QUESTION_LENGTH,
    MAX_QUESTIONS,
    FollowUp,
    FollowUpQuestions,
    validated_questions,
)
from app.domain.profile import GoalType, RatedSkill
from app.llm.deadline import overall_deadline
from app.llm.failures import AIResult

FOLLOW_UP_PROMPT = ChatPromptTemplate.from_messages(
    [
        (
            "system",
            f"You ask at most {MAX_QUESTIONS} short follow-up questions that make a"
            " developer's goal precise before their learning path is built, e.g. for"
            ' "build a RAG chatbot": "Which kind: Q&A over your docs or an agent with'
            ' tools?". Each question is a single choice with 2 to 5 options, or short'
            f" text, and has at most {MAX_QUESTION_LENGTH} characters. Never ask about"
            " time, hours per week, dates, deadlines or learning format: those are asked"
            " already. The developer's current skills come with their level and years:"
            " never ask about a skill's level or years of experience the list states. Ask"
            " nothing when the goal is precise enough. " + untrusted_note(GOAL, PROFILE),
        ),
        ("human", "Goal type: {goal_type}\nGoal: {goal_text}\nCurrent skills: {profile}"),
    ]
)


def follow_up_input(
    goal_text: str, goal_type: GoalType, profile: Sequence[RatedSkill]
) -> dict[str, str]:
    """The question prompt's variables: the goal and the developer's skill profile, each
    in its untrusted block; an empty profile is the plain "none"."""
    return {
        "goal_type": goal_type.value,
        "goal_text": untrusted(GOAL, goal_text),
        "profile": untrusted_or(PROFILE, "\n".join(f"- {skill}" for skill in profile)),
    }


async def ask_follow_ups(
    goal_text: str,
    goal_type: GoalType,
    context: PlannerContext,
    profile: Sequence[RatedSkill] = (),
) -> AIResult[tuple[FollowUp, ...]]:
    """The generated follow-up questions for a goal, knowing the developer's skill
    profile; none when the AI failed."""
    async with (
        overall_deadline(context.deadline_seconds),
        context.chat_models.tracing_scope(),
    ):
        return await context.chat_models.ask(
            "ask_follow_ups",
            FOLLOW_UP_PROMPT,
            FollowUpQuestions,
            follow_up_input(goal_text, goal_type, profile),
            validate=validated_questions,
            fallback=(),
        )
