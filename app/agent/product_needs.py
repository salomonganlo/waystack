"""Product needs: the chat model ranks the target skills a project's first working version
cannot ship without (#112). No job search is made.

One call through `ChatModels.ask` (D21) under the request's overall deadline (D17). The
project description, the follow-up answers and the target skill names are developer-typed,
so each is an untrusted block (D32); the runway never reaches the prompt (D28). Any failure
(outage switch, no model, timeout, provider error, bad key, an answer that ranks no target
skill) gives no ranking: the caller keeps the template priority and shows the AI
unavailable notice.
"""

from collections.abc import Mapping
from dataclasses import dataclass

from langchain_core.prompts import ChatPromptTemplate

from app.agent.graph import PlannerContext
from app.domain.evidence import FOLLOW_UP_ANSWERS, untrusted, untrusted_note
from app.domain.follow_ups import FollowUpAnswer, answers_block
from app.domain.gap import SkillKey
from app.domain.market import MAX_SUGGESTIONS
from app.domain.product_needs import Need, ProductNeedsAnswer, validated_needs
from app.domain.profile import MAX_GOAL_TEXT
from app.domain.skill_matcher import SkillMatcher
from app.llm.deadline import overall_deadline
from app.llm.failures import AIResult

PROJECT, TARGET_SKILLS = "PROJECT_DESCRIPTION", "TARGET_SKILLS"

NEEDS_PROMPT = ChatPromptTemplate.from_messages(
    [
        (
            "system",
            "You plan the first working version of a developer's project. From the target"
            " skills listed, rank the ones that first version cannot ship without, most"
            " needed first, and leave out the ones it can ship without; e.g. for a booking"
            " app: a web framework, authentication and a database first, payments later."
            " Name each target skill exactly as listed. You may add at most"
            f" {MAX_SUGGESTIONS} other skills the first version needs too, after the ranked"
            " ones.\n" + untrusted_note(PROJECT, FOLLOW_UP_ANSWERS, TARGET_SKILLS),
        ),
        (
            "human",
            "Project: {project}\nFollow-up answers:\n{follow_up_answers}\n"
            "Target skills:\n{target_skills}",
        ),
    ]
)


@dataclass(frozen=True, slots=True)
class NeedsBrief:
    """What a ranking is asked about: the project, its answers and its target skills, with
    every known skill's name to check the answer against. No runway, no profile."""

    description: str
    follow_ups: tuple[FollowUpAnswer, ...]
    targets: tuple[SkillKey, ...]
    skill_names: Mapping[SkillKey, str]


async def rank_product_needs(
    brief: NeedsBrief, context: PlannerContext
) -> AIResult[tuple[Need, ...] | None]:
    """The product needs, most needed first; None (with the failure) when the AI failed."""
    matcher = SkillMatcher(brief.skill_names)
    target_names = "\n".join(f"- {brief.skill_names[skill]}" for skill in brief.targets)
    async with (
        overall_deadline(context.deadline_seconds),
        context.chat_models.tracing_scope(),
    ):
        return await context.chat_models.ask(
            "rank_product_needs",
            NEEDS_PROMPT,
            ProductNeedsAnswer,
            {
                "project": untrusted(PROJECT, brief.description, MAX_GOAL_TEXT),
                "follow_up_answers": answers_block(brief.follow_ups),
                "target_skills": untrusted(TARGET_SKILLS, target_names),
            },
            validate=lambda answer: validated_needs(answer, matcher, brief.targets),
            fallback=None,
        )
