"""One evidence submission, around its AI review: `start_review` checks it and says what to
review, `store_review` keeps the attempt and completes the step on a done verdict.

Both are plain database work without a request, for any route that takes evidence; the caller
awaits `review` between them, and holds no transaction meanwhile (D15).
"""

from collections.abc import Mapping
from dataclasses import dataclass

from app.agent.evidence_review import (
    Checkpoint,
    EvidenceReview,
    ReviewerContext,
    review_evidence,
)
from app.domain.evidence import Evidence, Verdict
from app.domain.path import StepStatus
from app.llm.failures import AIResult
from app.models import EvidenceSubmission, Roadmap, Step
from app.roadmaps import Refusal, Roadmaps


@dataclass(frozen=True, slots=True)
class PendingReview:
    """A valid submission for a pending step, ready for the AI review."""

    roadmap: Roadmap
    step: Step
    evidence: Evidence
    checkpoint: Checkpoint


def start_review(
    roadmaps: Roadmaps, roadmap: Roadmap, step: Step, submitted: Mapping[str, object]
) -> PendingReview | Refusal:
    """The submission to review, or why its step takes none: only a pending step of the
    latest version is reviewed, so no AI call is made for the others. Evidence that breaks a
    rule raises pydantic's `ValidationError` (`EVIDENCE_ERRORS` words it)."""
    if refusal := roadmaps.can_complete(step):
        return refusal
    evidence = Evidence.model_validate(submitted)
    checkpoint = Checkpoint(roadmaps.skill_label(step), step.checkpoint, step.target_level)
    return PendingReview(roadmap, step, evidence, checkpoint)


async def review(pending: PendingReview, reviewer: ReviewerContext) -> AIResult[EvidenceReview]:
    """The AI's review of the submission; it reads plain data only, no database."""
    evidence = pending.evidence
    return await review_evidence(
        pending.checkpoint, evidence.text, evidence.link, reviewer, ai_use=evidence.ai_use
    )


def store_review(
    roadmaps: Roadmaps, pending: PendingReview, result: AIResult[EvidenceReview]
) -> Refusal | None:
    """Keep the attempt, whatever happens next, and complete the step on a done verdict; the
    refusal when the step was completed or replaced during the review."""
    reviewed = result.value.review
    assert pending.roadmap.id is not None  # a stored roadmap
    roadmaps.session.add(
        EvidenceSubmission.storing(
            pending.roadmap.id,
            pending.step,
            pending.evidence,
            reviewed,
            link_read=result.value.link_read,
        )
    )
    roadmaps.session.commit()
    if reviewed is None or reviewed.verdict is not Verdict.DONE:
        return None
    return roadmaps.complete(pending.step, StepStatus.DONE)
