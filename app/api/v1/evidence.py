"""JSON API: evidence for a step's checkpoint, and its AI review.

The DB work runs in the threadpool before and after the review, so no connection is held
while it is awaited (D15).
"""

from datetime import date
from typing import Self

from fastapi import APIRouter
from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from app.agent.evidence_review import EvidenceReview
from app.api.v1.ai import AiAnswer, ApiReviewer, ai_unavailable, model_switch
from app.api.v1.dependencies import ApiRoadmaps, OwnRoadmap
from app.api.v1.paths import AiUnavailable, PathOut, own_step, path_out, refused_step
from app.api.v1.problems import (
    INVALID_REQUEST,
    NOT_FOUND,
    REVIEW_RUNNING,
    STALE_STEP,
    STEP_ALREADY_DONE,
    WRITE_PROBLEMS,
    FieldError,
    ProblemError,
    problem_responses,
)
from app.api.v1.schemas import RequestModel
from app.domain.evidence import EVIDENCE_ERRORS, MAX_AI_USE, MAX_TEXT, MIN_TEXT, Verdict
from app.evidence import REVIEW_RUNNING as RUNNING_WORDS
from app.evidence import PendingReview, review, start_review, store_review
from app.llm.failures import AIResult
from app.models import EvidenceSubmission, Roadmap
from app.roadmaps import Refusal, Roadmaps
from app.running_checks import Elsewhere, ending_if_it_breaks
from app.utc import UtcDatetime
from app.web import RowId, Today, release_connection

router = APIRouter(
    prefix="/roadmaps/{roadmap_id}/steps/{step_id}",
    tags=["Progress"],
    responses=problem_responses(NOT_FOUND),
)


class NewEvidence(RequestModel):
    """What the developer did for a step's checkpoint."""

    model_config = ConfigDict(
        json_schema_extra={
            "examples": [
                {
                    "text": "I built a small API with two endpoints and a test for each.",
                    "link": "https://example.com/my-api",
                    "ai_use": "I asked it to explain an error, and wrote the fix myself.",
                }
            ]
        }
    )

    text: str = Field(
        description=f"A written answer or pasted code, in {MIN_TEXT} to {MAX_TEXT} characters."
    )
    link: str | None = Field(default=None, description="A public http(s) page that shows it.")
    ai_use: str | None = Field(
        default=None,
        description="How the developer used AI and what they changed, in at most"
        f" {MAX_AI_USE} characters.",
    )


class EvidenceOut(BaseModel):
    """One attempt at a step's checkpoint, with its review."""

    id: int
    text: str
    link: str | None
    link_read: bool | None = Field(
        description="Whether the review could read the page; none without a link."
    )
    ai_use: str | None
    verdict: Verdict | None = Field(description="None when the AI was unavailable.")
    hint: str | None = Field(description="What to do next, for `not_yet`.")
    submitted_at: UtcDatetime

    @classmethod
    def of(cls, attempt: EvidenceSubmission) -> Self:
        assert attempt.id is not None  # a stored attempt
        return cls(
            id=attempt.id,
            text=attempt.text,
            link=attempt.link,
            link_read=attempt.link_read,
            ai_use=attempt.ai_use,
            verdict=attempt.verdict,
            hint=attempt.hint,
            submitted_at=attempt.created_at,
        )


class ReviewOut(AiAnswer):
    """The review of the evidence just submitted, and the path after it."""

    verdict: Verdict | None = Field(description="None when the AI was unavailable.")
    hint: str | None = Field(description="What to do next, for `not_yet`.")
    link_read: bool | None = Field(
        description="Whether the review could read the page; none without a link."
    )
    ai_unavailable: AiUnavailable | None = Field(
        description="Set when the AI gave no review, or the AI budget did not allow reading the"
        " link: show it. The attempt is kept, and without a verdict the step can still be"
        " self-reported as done."
    )
    path: PathOut = Field(description="Re-planned, with new step IDs, after a `done` verdict.")


@router.get("/evidence", operation_id="list_evidence")
def list_evidence(roadmaps: ApiRoadmaps, roadmap: OwnRoadmap, step_id: RowId) -> list[EvidenceOut]:
    """The developer's attempts at the step's skill, the latest first. They stay with the
    skill when a re-plan gives its step a new ID."""
    step = own_step(roadmaps, roadmap, step_id)
    return [EvidenceOut.of(attempt) for attempt in roadmaps.attempts(roadmap).get(step.skill, ())]


@router.post(
    "/evidence",
    operation_id="submit_evidence",
    responses=problem_responses(*WRITE_PROBLEMS, STEP_ALREADY_DONE, STALE_STEP, REVIEW_RUNNING),
)
async def submit_evidence(
    roadmaps: ApiRoadmaps,
    roadmap: OwnRoadmap,
    today: Today,
    reviewer: ApiReviewer,
    step_id: RowId,
    evidence: NewEvidence,
) -> ReviewOut:
    """Have the AI review evidence for a pending step of the current path. A `done` verdict
    completes the step as a self-report does. Every reviewed attempt is kept, even when the
    step was completed or replaced during the review, which is then a conflict. A roadmap has
    one review at a time: evidence sent during one is refused, and neither reviewed nor kept."""
    pending = await run_in_threadpool(_start, roadmaps, roadmap, step_id, evidence)
    async with ending_if_it_breaks(roadmaps.session, pending.claim):
        result = await review(pending, reviewer)
        return await run_in_threadpool(_answer, roadmaps, today, pending, result)


def _start(
    roadmaps: Roadmaps, roadmap: Roadmap, step_id: int, evidence: NewEvidence
) -> PendingReview:
    step = own_step(roadmaps, roadmap, step_id)
    try:
        pending = start_review(roadmaps, roadmap, step, evidence.model_dump(exclude_none=True))
    except ValidationError as exc:
        fields = dict.fromkeys(str(error["loc"][0]) for error in exc.errors())
        errors = [FieldError(location=f"body.{f}", message=EVIDENCE_ERRORS[f]) for f in fields]
        detail = " ".join(error.message for error in errors)
        raise ProblemError(INVALID_REQUEST, detail, errors=errors) from exc
    if isinstance(pending, Refusal):
        raise refused_step(pending, "Nothing was reviewed: read the path again.")
    if isinstance(pending, Elsewhere):
        raise ProblemError(REVIEW_RUNNING, RUNNING_WORDS)
    release_connection(roadmaps.session)
    return pending


def _answer(
    roadmaps: Roadmaps, today: date, pending: PendingReview, result: AIResult[EvidenceReview]
) -> ReviewOut:
    """Store the review and answer with it and the path as it is now."""
    if refusal := store_review(roadmaps, pending, result):
        raise refused_step(
            refusal, "It changed during the review. The attempt is kept: read the path again."
        )
    reviewed = result.value.review
    return ReviewOut(
        verdict=reviewed.verdict if reviewed else None,
        hint=reviewed.hint if reviewed else None,
        link_read=result.value.link_read,
        ai_unavailable=ai_unavailable(result),
        model_switch=model_switch(),
        path=path_out(roadmaps, pending.roadmap, today),
    )
