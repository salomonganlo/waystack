"""Follow-up questions: up to three questions from the chat model that make a goal precise.

Any failure (outage switch, no model, timeout, provider error, bad key, invalid
questions) gives no generated questions: only the fixed ones are asked, and the result
carries the reason for the AI unavailable notice.
"""

import logging

from langchain_core.prompts import ChatPromptTemplate

from app.agent.graph import PlannerContext
from app.domain.follow_ups import (
    MAX_QUESTION_LENGTH,
    MAX_QUESTIONS,
    FollowUp,
    FollowUpQuestions,
    validated_questions,
)
from app.domain.profile import GoalType
from app.llm.deadline import overall_deadline
from app.llm.failures import AIOutage, AIResult, failure_reason

logger = logging.getLogger(__name__)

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
            " already. Ask nothing when the goal is precise enough.",
        ),
        ("human", "Goal type: {goal_type}\nGoal: {goal_text}"),
    ]
)


async def ask_follow_ups(
    goal_text: str, goal_type: GoalType, context: PlannerContext
) -> AIResult[tuple[FollowUp, ...]]:
    """The generated follow-up questions for a goal; none when the AI failed."""
    async with (
        overall_deadline(context.deadline_seconds),
        context.chat_models.tracing_scope(),
    ):
        try:
            if context.ai_outage:
                raise AIOutage
            chain = FOLLOW_UP_PROMPT | context.chat_models.structured(
                FollowUpQuestions, node="ask_follow_ups"
            )
            answer = await chain.ainvoke({"goal_type": goal_type.value, "goal_text": goal_text})
            questions = validated_questions(answer)
        except Exception as error:  # every failure has the same fallback: no questions
            reason = failure_reason(error)
            # The class name only: a provider's message may quote the request or the key.
            logger.warning("Follow-up questions skipped (%s): %s", type(error).__name__, reason)
            await context.chat_models.record_outcome("ask_follow_ups", reason)
            return AIResult((), ai_available=False, reason=reason)
        await context.chat_models.record_outcome("ask_follow_ups", None)
        return AIResult(questions, ai_available=True)
