"""One enrichment attempt of a path version, around its AI calls: `start_enrichment` claims
the attempt and says what to ask, `store_enrichment` keeps what came back (D16, D47).

Both are plain database work without a request, for any route that enriches a path; the
caller awaits `enrich_path` between them, and holds no transaction meanwhile (D15).
"""

from collections.abc import Sequence
from dataclasses import dataclass

from app.agent.path_enrichment import Enrichment, PathBrief, StepBrief
from app.domain.enrichment import TextSource
from app.domain.follow_ups import FollowUpAnswer
from app.domain.profile import RatedSkill
from app.llm.asking import current_request
from app.llm.failures import SEARCH_UNAVAILABLE, UNUSABLE_ANSWER
from app.models import PathVersion, Roadmap, Step
from app.roadmap_page import change_rows
from app.roadmaps import Roadmaps


@dataclass(frozen=True, slots=True)
class StartedEnrichment:
    """A claimed attempt at a path version, and what the AI is told about it."""

    version_id: int
    attempt: int
    path: PathBrief


def start_enrichment(
    roadmaps: Roadmaps,
    roadmap: Roadmap,
    version: PathVersion,
    profile: Sequence[RatedSkill],
    *,
    may_cost: bool,
) -> StartedEnrichment | None:
    """Claim the version's next attempt; None when no paid call may run: nothing is left to
    do, or the claim was refused. What an earlier version has by now is carried over and the
    brief read after the claim, so it never holds what an attempt that just ended has stored.
    Of a path longer than the limit, one attempt takes the first steps still to do. An
    attempt that cannot reach a paid service (`may_cost` false) is not counted."""
    if not version.needs_enrichment:
        return None
    attempt = roadmaps.claim_enrichment(version, counted=may_cost)
    if attempt is None:
        return None
    assert version.id is not None  # a stored version
    roadmaps.carry_enrichment(version)
    if not version.needs_enrichment:
        roadmaps.end_enrichment_claim(version.id, attempt)
        roadmaps.session.commit()
        return None
    steps, changes = version.steps, version.changes
    label = roadmaps.labeller([*(s.skill for s in steps), *(c.skill for c in changes)])
    to_write = [step for step in steps if step.text_source is TextSource.PENDING]
    to_search = [step for step in steps if step.resources_source is TextSource.PENDING]
    most = roadmaps.limits.path_steps

    def brief(step: Step) -> StepBrief:
        return StepBrief(step.position, label(step.skill), step.current_level, step.target_level)

    path = PathBrief(
        goal_text=roadmap.goal_text,
        goal_type=roadmap.goal_type,
        preferred_format=roadmap.preferred_format,
        profile=tuple(profile),
        follow_up_answers=tuple(FollowUpAnswer(f.question, f.answer) for f in roadmap.follow_ups),
        to_write=tuple(map(brief, to_write[:most])),
        to_search=tuple(map(brief, to_search[:most])),
        changes=tuple(
            f"{row.change.kind}: {row.label} ({row.change.target_level}), {row.reason}"
            for row in change_rows(version, roadmaps.graph, label)
            if version.summary_source is TextSource.PENDING
        ),
    )
    return StartedEnrichment(version.id, attempt, path)


def store_enrichment(
    roadmaps: Roadmaps, started: StartedEnrichment, enrichment: Enrichment, *, search_on: bool
) -> None:
    """Store the enrichment and end its claim; nothing when the claim expired and another
    attempt took it.

    A step takes the AI's text or resources, keeps its fallback for good after an unusable
    answer, or stays to do after any other failure. Without a Tavily key (`search_on`
    false) the doc links kept for good are a setting, not a failure (#193). An attempt whose
    paid calls the budget all refused does not count: the version keeps it for later (D58).
    """
    request = current_request()
    counted = request is None or not request.paid_nothing
    if roadmaps.end_enrichment_claim(started.version_id, started.attempt, counted=counted):
        _store(roadmaps.session.get_one(PathVersion, started.version_id), enrichment, search_on)
    roadmaps.session.commit()


def _store(version: PathVersion, enrichment: Enrichment, search_on: bool) -> None:
    for step in version.steps:
        if step.text_source is TextSource.PENDING:
            if text := enrichment.texts.get(step.position):
                step.store_text(text)
            elif (failure := enrichment.text_failures.get(step.position)) and failure.final:
                step.store_text(None)
        if step.resources_source is TextSource.PENDING:
            if links := enrichment.resources.get(step.position):
                step.store_resources(links)
            elif step.position in enrichment.no_resources:
                step.store_resources(None)
    summary_failure = enrichment.summary_failure
    if version.summary_source is TextSource.PENDING:
        if enrichment.summary:
            version.summary, version.summary_source = enrichment.summary, TextSource.AI
        elif summary_failure and summary_failure.final:
            version.summary_source = TextSource.FALLBACK
    # A reason already given for the step text is not said again for the other parts.
    others = (
        *enrichment.search_reasons,
        summary_failure and summary_failure.reason,
        *_kept_fallbacks(version, search_on),
    )
    reasons = (
        _step_text_reason(version.steps, enrichment.text_reasons),
        *(reason for reason in others if reason not in enrichment.text_reasons),
    )
    version.ai_unavailable_reason = "; ".join(dict.fromkeys(filter(None, reasons))) or None


def _step_text_reason(steps: list[Step], reasons: tuple[str, ...]) -> str | None:
    """Why steps show their template text: this attempt's `reasons`, and an unusable
    answer kept for good from any attempt; when only some steps do, how many of all (#184)."""
    kept_for_good = any(step.text_source is TextSource.FALLBACK for step in steps)
    why = tuple(dict.fromkeys((*reasons, *[UNUSABLE_ANSWER] * kept_for_good)))
    if not why:
        return None
    kept = sum(step.text_source is not TextSource.AI for step in steps)
    if kept == len(steps):
        return "; ".join(why)
    return f"{kept} of {len(steps)} steps kept their standard text ({', '.join(why)})"


def _kept_fallbacks(version: PathVersion, search_on: bool) -> list[str]:
    """Why the version still shows a summary or doc links kept for good from an earlier
    attempt; doc links kept without a Tavily key are no failure."""
    no_links = search_on and any(
        step.resources_source is TextSource.FALLBACK for step in version.steps
    )
    unusable = version.summary_source is TextSource.FALLBACK
    return [UNUSABLE_ANSWER] * unusable + [SEARCH_UNAVAILABLE] * no_links
