"""Planning core, product needs: what a building roadmap's first working version cannot ship
without, as the LLM ranks it, checked against the known skills. Pure: no I/O.

Which source sets a roadmap's priority follows from its goal (#112): a role goal follows
market demand, a project goal its product needs, and a new-stack goal whichever its "for a
job, or to build something?" answer picks (no answer: a job, as before the question).
"""

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from enum import StrEnum

from pydantic import BaseModel, Field

from app.domain.gap import SkillKey, TargetSkill
from app.domain.market import (
    MAX_CANDIDATE_LENGTH,
    NewSkill,
    decode_skill,
    encode_skill,
    market_ordered,
)
from app.domain.profile import GoalType
from app.domain.skill_matcher import SkillMatcher
from app.domain.unusable_answer import UnusableAnswer

MAX_NEEDS = 20  # names kept from one answer: ranked target skills and suggestions together


class Purpose(StrEnum):
    """The answer to a new-stack goal's "for a job, or to build something?"."""

    JOB = "job"
    BUILD = "build"


class PrioritySource(StrEnum):
    """What orders a roadmap's target skills, before the template's priority."""

    MARKET_DEMAND = "market demand"
    PRODUCT_NEEDS = "product needs"


def priority_source(goal_type: GoalType, purpose: Purpose | None) -> PrioritySource:
    """Role: market demand. Project: product needs. New stack: as its answer says."""
    if goal_type is GoalType.PROJECT or (
        goal_type is GoalType.NEW_STACK and purpose is Purpose.BUILD
    ):
        return PrioritySource.PRODUCT_NEEDS
    return PrioritySource.MARKET_DEMAND


class ProductNeedsAnswer(BaseModel):
    """The skills a project's first working version cannot ship without."""

    needs: list[str] = Field(
        description="Skill names, most needed first: the listed target skills the first"
        " working version cannot ship without, by their listed name, then at most 5 other"
        " skills it needs too."
    )


type Need = SkillKey | NewSkill


class InvalidNeeds(UnusableAnswer):
    """The LLM's answer ranks none of the goal's target skills."""


def validated_needs(
    answer: ProductNeedsAnswer, matcher: SkillMatcher, targets: Iterable[SkillKey]
) -> tuple[Need, ...]:
    """The needs of `answer` in its order, each once: a name the matcher knows (graph,
    custom or baseline skill) as that skill, any other as a `NewSkill` (blank or too long
    names are dropped: LLM output). At most `MAX_NEEDS`. Raise `InvalidNeeds` when none of
    them is one of `targets`: nothing to order by."""
    needs: dict[Need, None] = {}
    for raw in answer.needs:
        name = " ".join(raw.split())
        if keys := matcher.resolve(name):
            needs.update(dict.fromkeys(sorted(keys, key=encode_skill)))
        elif name and len(name) <= MAX_CANDIDATE_LENGTH:
            needs.setdefault(NewSkill(name), None)
    kept = tuple(needs)[:MAX_NEEDS]
    if set(targets).isdisjoint(kept):
        raise InvalidNeeds("no target skill is ranked")
    return kept


def encode_need(need: Need) -> dict[str, str]:
    """A need as stored in JSON: a known skill's token, or a new skill's name."""
    if isinstance(need, NewSkill):
        return {"name": need.name}
    return {"skill": encode_skill(need)}


def decode_need(stored: Mapping[str, str]) -> Need:
    if "skill" in stored:
        return decode_skill(stored["skill"])
    return NewSkill(stored["name"])


def needs_ranking(needs: Iterable[Need], targets: Iterable[SkillKey]) -> list[SkillKey]:
    """The target skills among `needs`, most needed first."""
    wanted = set(targets)
    return [need for need in needs if not isinstance(need, NewSkill) and need in wanted]


def needs_ordered(targets: Sequence[TargetSkill], ranking: Sequence[SkillKey]) -> list[TargetSkill]:
    """The targets with the ranked ones first, in rank order, then the others in the
    template's order. Priorities are renumbered from 1, so parents still come first: the
    rank is weighed as market demand is, one renumbering rule for both sources."""
    weights = {skill: float(len(ranking) - rank) for rank, skill in enumerate(ranking)}
    return market_ordered(targets, weights)


@dataclass(frozen=True, slots=True)
class NeedsShift:
    """A target skill's rank in the product needs before and after a refresh (None: not
    ranked, or no earlier ranking)."""

    before: int | None
    after: int | None


@dataclass(frozen=True, slots=True)
class NeedsView:
    """A building roadmap's product needs as the page shows them: the target skills ranked,
    most needed first, and the suggestions (needs outside the goal that the developer has
    neither in the gap nor in the profile, nor excluded). `ranked_for` is the project
    description of the stored ranking (None before the first one)."""

    description: str
    ranked_for: str | None
    ranking: list[SkillKey]
    suggestions: list[Need]

    @property
    def needs_refresh(self) -> bool:
        """Never ranked, or ranked for another project description."""
        return self.ranked_for != self.description

    @property
    def skills(self) -> list[SkillKey]:
        """The known skills the view names, for their labels."""
        return [*self.ranking, *(s for s in self.suggestions if not isinstance(s, NewSkill))]


MAX_NEEDS_SUGGESTIONS = 5


def needs_view(
    description: str,
    ranked_for: str | None,
    needs: Sequence[Need],
    targets: Iterable[SkillKey],
    known: Iterable[SkillKey],
) -> NeedsView:
    """The view of `needs` (as stored, new names already resolved where a skill has their
    name) for a roadmap with these `targets` and `known` skills. Suggestions are only an
    offer: at most `MAX_NEEDS_SUGGESTIONS`, in the model's order."""
    targets, known = set(targets), set(known)
    suggestions = [
        need
        for need in needs
        if isinstance(need, NewSkill) or (need not in targets and need not in known)
    ]
    return NeedsView(
        description,
        ranked_for,
        needs_ranking(needs, targets),
        suggestions[:MAX_NEEDS_SUGGESTIONS],
    )
