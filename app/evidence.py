"""One evidence submission, around its AI review: `start_review` checks it, claims the review
and says what to review, `store_review` keeps the attempt, completes the step on a done verdict
and ends the claim.

Both are plain database work without a request, for any route that takes evidence; the caller
awaits `review` between them, inside `ending_if_it_breaks`, and holds no transaction meanwhile
(D15).
"""

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime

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
from app.running_checks import Claimed, Elsewhere, claim_check, end_check, give_up

REVIEW_RUNNING = (
    "Another review of this roadmap's evidence is still running, so this evidence was not sent to"
    " the AI. Try again in a minute."
)
"""What to say to a request that finds a review `Elsewhere`."""


@dataclass(frozen=True, slots=True)
class PendingReview:
    """A valid submission for a pending step, ready for the AI review that it has claimed."""

    roadmap: Roadmap
    step: Step
    claim: Claimed[Evidence]
    checkpoint: Checkpoint


def start_review(
    roadmaps: Roadmaps, roadmap: Roadmap, step: Step, submitted: Mapping[str, object]
) -> PendingReview | Refusal | Elsewhere:
    """The submission to review, or why its step takes none: only a pending step of the
    latest version is reviewed, so no AI call is made for the others. `Elsewhere` while another
    request reviews evidence for this roadmap. A review to make leaves no transaction open, and
    an error after its claim ends the claim. Evidence that breaks a rule raises pydantic's
    `ValidationError` (`EVIDENCE_ERRORS` words it)."""
    if refusal := roadmaps.can_complete(step):
        return refusal
    evidence = Evidence.model_validate(submitted)
    checkpoint = Checkpoint(roadmaps.skill_label(step), step.checkpoint, step.target_level)
    assert roadmap.id is not None  # a stored roadmap
    claim = claim_check(
        roadmaps.session,
        roadmap.id,
        evidence,
        datetime.now(UTC),
        roadmaps.limits.enrichment_lease,
    )
    if isinstance(claim, Elsewhere):
        return claim
    try:
        # Again: the review before this one may have completed the step since the first look.
        if refusal := roadmaps.can_complete(step):
            _end_review(roadmaps, claim)
            return refusal
        roadmaps.session.commit()  # no connection is held during the review (D15)
    except BaseException:
        give_up(roadmaps.session, claim.id)
        raise
    return PendingReview(roadmap, step, claim, checkpoint)


async def review(pending: PendingReview, reviewer: ReviewerContext) -> AIResult[EvidenceReview]:
    """The AI's review of the submission; it reads plain data only, no database."""
    evidence = pending.claim.brief
    return await review_evidence(
        pending.checkpoint, evidence.text, evidence.link, reviewer, ai_use=evidence.ai_use
    )


def store_review(
    roadmaps: Roadmaps, pending: PendingReview, result: AIResult[EvidenceReview]
) -> Refusal | None:
    """Keep the attempt, whatever happens next, and complete the step on a done verdict; the
    refusal when the step was completed (self-reported too) or replaced during the review. The
    claim ends last: the next review then finds the step as this one left it."""
    reviewed = result.value.review
    assert pending.roadmap.id is not None  # a stored roadmap
    roadmaps.session.add(
        EvidenceSubmission.storing(
            pending.roadmap.id,
            pending.step,
            pending.claim.brief,
            reviewed,
            link_read=result.value.link_read,
        )
    )
    roadmaps.session.commit()
    refusal = None
    if reviewed is not None and reviewed.verdict is Verdict.DONE:
        refusal = roadmaps.complete(pending.step, StepStatus.DONE)
    _end_review(roadmaps, pending.claim)
    return refusal


def _end_review(roadmaps: Roadmaps, claim: Claimed[Evidence]) -> None:
    """Without a result: nobody waits for one, and the next evidence gets a review of its own."""
    end_check(roadmaps.session, claim.id, AIResult(None))
