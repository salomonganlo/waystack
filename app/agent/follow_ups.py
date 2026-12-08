"""Follow-up questions: up to three questions from the chat model that make a goal precise.

Any failure (outage switch, no model, timeout, provider error, bad key, invalid
questions) gives no generated questions: only the fixed ones are asked, and the result
carries the reason for the AI unavailable notice.
"""

from langchain_core.prompts import ChatPromptTemplate

from app.agent.graph import PlannerContext
from app.domain.evidence import GOAL, untrusted, untrusted_note
from app.domain.follow_ups import (
    MAX_QUESTION_LENGTH,
    MAX_QUESTIONS,
    FollowUp,
    FollowUpQuestions,
    validated_questions,
)
from app.domain.profile import GoalType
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
            " already. Ask nothing when the goal is precise enough. " + untrusted_note(GOAL),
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
        return await context.chat_models.ask(
            "ask_follow_ups",
            FOLLOW_UP_PROMPT,
            FollowUpQuestions,
            {"goal_type": goal_type.value, "goal_text": untrusted(GOAL, goal_text)},
            validate=validated_questions,
            fallback=(),
        )
