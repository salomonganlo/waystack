"""What the roadmap page shows, built from loaded data: the deadline, the market panel, the
product needs, the adjustments, the reasons of a path change and the AI unavailable notice.
Pure: no request, no session (D20 loads, this builds)."""

from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, replace
from datetime import date
from enum import StrEnum

from app.domain.domains import domain_key
from app.domain.gap import AdjustmentKind, CustomSkillRef, Gap, GapItem, SkillKey
from app.domain.market import (
    NICE_WEIGHT,
    STALE_AFTER_DAYS,
    CompanyPosts,
    MarketSuggestion,
    NewSkill,
    Post,
    SampleExplanation,
    SearchScope,
    mention_counts,
    nice_counts,
    percent,
    required_counts,
    sample_explanation,
    whole,
)
from app.domain.path import Forecast, forecast
from app.domain.product_needs import Need, NeedsView, PrioritySource
from app.domain.profile import GoalSource, Level
from app.domain.replan import ChangeReason
from app.domain.runway import (
    DeadlineLine,
    PathStep,
    RunwayStatus,
    deadline_line,
    default_buffer_weeks,
    learning_deadline,
    runway_status,
)
from app.domain.skill_graph import SkillGraph
from app.domain.target_companies import company_key
from app.llm.failures import joined_reasons
from app.models import (
    Developer,
    GapAdjustment,
    MarketSnapshot,
    PathChange,
    PathVersion,
    Roadmap,
    Step,
    TargetCompany,
)


@dataclass(frozen=True, slots=True)
class ChangeRow:
    """A line of a path diff as the "What changed" panel shows it."""

    change: PathChange
    label: str
    reason: str


@dataclass(frozen=True, slots=True)
class AdjustmentRow:
    """A stored gap adjustment as the "Your adjustments" list shows it."""

    adjustment: GapAdjustment
    label: str
    capped: bool = False  # an add of a mandatory skill above Beginner: it counts at Beginner


@dataclass(frozen=True, slots=True)
class SuggestionRow:
    """A market suggestion as the panel shows it; `name` is what the add route takes."""

    skill: SkillKey | NewSkill
    name: str
    count: int  # posts that list the skill
    percent: int  # its demand as a share of the posts
    companies: tuple[str, ...] = ()  # the target companies whose posts ask for it

    @property
    def is_custom(self) -> bool:
        """A custom skill, stored or new: not in the skill graph."""
        return isinstance(self.skill, CustomSkillRef | NewSkill)


class CompanyStatus(StrEnum):
    """What the last market check found for a target company."""

    PENDING = "pending"  # named since the snapshot was taken: not searched yet
    FAILED = "failed"  # its search failed
    FOUND = "found"
    NONE = "none"  # searched: no current posts found


@dataclass(frozen=True, slots=True)
class CompanySkill:
    """A skill a target company's posts ask for, and in how many of them."""

    skill: SkillKey
    label: str
    posts: int


@dataclass(frozen=True, slots=True)
class CompanyRow:
    """A target company as the panel shows it: its posts and the skills they ask for."""

    company: TargetCompany
    status: CompanyStatus
    posts: tuple[Post, ...]
    skills: list[CompanySkill]


def company_rows(
    companies: Sequence[TargetCompany],
    groups: Sequence[CompanyPosts] | None,
    label: Callable[[SkillKey], str],
) -> list[CompanyRow]:
    """Each target company with what the snapshot's search found for it, if anything;
    `groups` None: this request's search failed, so none could be searched."""
    searched = {company_key(group.company): group for group in groups or ()}
    found: list[CompanyRow] = []
    for company in companies:
        if groups is None:
            found.append(CompanyRow(company, CompanyStatus.FAILED, (), []))
            continue
        match searched.get(company.name_key):
            case None:
                found.append(CompanyRow(company, CompanyStatus.PENDING, (), []))
            case CompanyPosts(failed=True):
                found.append(CompanyRow(company, CompanyStatus.FAILED, (), []))
            case CompanyPosts(posts=()):
                found.append(CompanyRow(company, CompanyStatus.NONE, (), []))
            case CompanyPosts(posts=posts):
                skills = [
                    CompanySkill(skill, label(skill), count)
                    for skill, count in mention_counts(posts).items()
                ]
                skills.sort(key=lambda asked: (-asked.posts, asked.label.casefold()))
                found.append(CompanyRow(company, CompanyStatus.FOUND, posts, skills))
    return found


@dataclass(frozen=True, slots=True)
class NeedRow:
    """A product need as the panel shows it: a ranked target skill (`rank` from 1) or a
    suggestion (no rank); `name` is what the add route takes."""

    skill: Need
    name: str
    rank: int | None = None

    @property
    def is_custom(self) -> bool:
        """A custom skill, stored or new: not in the skill graph."""
        return isinstance(self.skill, CustomSkillRef | NewSkill)


@dataclass(frozen=True, slots=True)
class NeedsPanel:
    """The product needs panel of a building roadmap."""

    view: NeedsView
    ranked: list[NeedRow]
    suggestions: list[NeedRow]


def _suggestion_name(
    skill: SkillKey | NewSkill, graph: SkillGraph, label: Callable[[SkillKey], str]
) -> str:
    match skill:
        case NewSkill(name):
            return name  # what the add route stores as a custom skill
        case CustomSkillRef():
            return label(skill)
        case int():
            return graph[skill].name


def suggestion_rows(
    suggestions: Iterable[MarketSuggestion], graph: SkillGraph, label: Callable[[SkillKey], str]
) -> list[SuggestionRow]:
    return [
        SuggestionRow(
            found.skill,
            _suggestion_name(found.skill, graph, label),
            found.count,
            found.percent,
            found.companies,
        )
        for found in suggestions
    ]


def needs_panel(view: NeedsView, graph: SkillGraph, label: Callable[[SkillKey], str]) -> NeedsPanel:
    return NeedsPanel(
        view,
        [NeedRow(skill, label(skill), rank) for rank, skill in enumerate(view.ranking, start=1)],
        [NeedRow(need, _suggestion_name(need, graph, label)) for need in view.suggestions],
    )


@dataclass(frozen=True, slots=True)
class Deadline:
    """A roadmap's learning deadline, where its path crosses it, and its buffer."""

    date: date | None
    uses_runway: bool
    buffer_weeks: int
    buffer_is_guess: bool
    buffer_kind: str  # "job-search" (market demand) or "launch" (product needs)
    line: DeadlineLine
    late_step_ids: frozenset[int | None]
    runway: RunwayStatus | None  # its age and whether its end has passed (#131)
    learning_over: bool  # past the learning deadline, runway not yet over: only the buffer left


def developer_runway(developer: Developer, today: date) -> RunwayStatus | None:
    """The developer's runway seen from `today`, or None without one."""
    if developer.runway_end is None or developer.runway_set_on is None:
        return None
    return runway_status(developer.runway_set_on, developer.runway_end, today)


def roadmap_deadline(
    developer: Developer, roadmap: Roadmap, steps: Sequence[Step], today: date
) -> Deadline:
    """The learning deadline (runway end minus the buffer, else the target date) and the
    steps of the path that end after it. Done steps are never late."""
    buffer_weeks = (
        default_buffer_weeks(roadmap.priority_source)
        if roadmap.buffer_weeks is None
        else roadmap.buffer_weeks
    )
    deadline = learning_deadline(developer.runway_end, buffer_weeks, roadmap.target_date)
    remaining = [step for step in steps if not step.is_done]
    line = (
        deadline_line(
            [PathStep(s.estimate_hours, s.current_level, s.target_level) for s in remaining],
            roadmap.hours_per_week,
            today,
            deadline,
        )
        if deadline is not None and developer.runway_end is not None
        else DeadlineLine(None, None)
    )
    late = remaining[line.first_late :] if line.first_late is not None else []
    return Deadline(
        deadline,
        developer.runway_end is not None,
        buffer_weeks,
        roadmap.buffer_weeks is None,
        "launch" if roadmap.priority_source is PrioritySource.PRODUCT_NEEDS else "job-search",
        line,
        frozenset(step.id for step in late),
        developer_runway(developer, today),
        deadline is not None
        and developer.runway_end is not None
        and deadline < today <= developer.runway_end,
    )


def path_forecast(
    roadmap: Roadmap, steps: Sequence[Step], today: date, deadline: date | None
) -> Forecast:
    """When the path's remaining `steps` end at the roadmap's hours a week, and whether
    that is by `deadline` (None without one)."""
    remaining = sum(step.estimate_hours for step in steps if not step.is_done)
    return forecast(remaining, roadmap.hours_per_week, today, deadline)


def _reason(change: PathChange, graph: SkillGraph) -> str:
    """The reason of a path diff line in words."""
    if change.reason is ChangeReason.MARKET:
        if change.before_percent is None:
            return f"market demand: in {change.after_percent}% of job posts"
        return (
            f"market demand moved from {change.before_percent}% to"
            f" {change.after_percent}% of job posts"
        )
    if change.reason in (ChangeReason.NEEDS, ChangeReason.DESCRIPTION):
        return _needs_reason(change)
    if change.implied_for is None:
        return change.reason
    return f"{change.reason} {graph[change.implied_for].name}"


def _needs_reason(change: PathChange) -> str:
    """How a product needs refresh moved a skill, after a new project description or not."""
    before, after = change.before_rank, change.after_rank
    if after is None:
        moved = "not needed for your first version"
    elif before is None:
        moved = f"#{after} for your first version"
    else:
        moved = f"moved from #{before} to #{after} for your first version"
    prefix = "project description changed, " if change.reason is ChangeReason.DESCRIPTION else ""
    return f"{prefix}product needs: {moved}"


def adjustment_rows(
    adjustments: Sequence[GapAdjustment], gap: Gap, label: Callable[[SkillKey], str]
) -> list[AdjustmentRow]:
    """One row per skill: its latest stored adjustment, the one the gap applies (the later
    of an add and an exclusion wins), so undo goes back to the one before. A stored
    exclusion of a mandatory skill is ignored, so it is not listed; an add of one above
    Beginner is marked as capped."""
    mandatory = {item.skill for item in (*gap.items, *gap.covered) if item.mandatory}
    latest: dict[SkillKey, GapAdjustment] = {}  # in the order of each skill's latest change
    for adjustment in adjustments:
        if adjustment.kind is AdjustmentKind.EXCLUDE and adjustment.skill in gap.restored:
            continue
        latest.pop(adjustment.skill, None)
        latest[adjustment.skill] = adjustment
    return [
        AdjustmentRow(
            adjustment,
            label(adjustment.skill),
            capped=adjustment.skill in mandatory
            and adjustment.level is not None
            and adjustment.level is not Level.BEGINNER,
        )
        for adjustment in latest.values()
    ]


def change_rows(
    version: PathVersion, graph: SkillGraph, label: Callable[[SkillKey], str]
) -> list[ChangeRow]:
    """The version's path diff, each line with its skill's label and its reason in words."""
    return [
        ChangeRow(change, label(change.skill), _reason(change, graph)) for change in version.changes
    ]


@dataclass(frozen=True, slots=True)
class SkillShare:
    """How many of the snapshot's posts name a skill of the gap, and their share."""

    skill: SkillKey
    label: str
    required: int  # posts asking for it as a must
    nice: int  # posts asking for it as nice to have
    percent: int

    @property
    def count(self) -> int | float:
        """The demand: required as 1, nice to have as one half."""
        return whole(self.required + NICE_WEIGHT * self.nice)


@dataclass(frozen=True, slots=True)
class MarketView:
    """A role roadmap's market snapshot as the page shows it. `notice` is the market data
    notice (too few posts, or the search widened): nothing failed, so it is not the AI
    unavailable notice. `refresh_offered`: older than 30 days."""

    snapshot: MarketSnapshot
    posts: list[Post]
    shares: list[SkillShare]
    orders: bool  # enough posts: the path follows market demand
    explanation: SampleExplanation
    notice: str | None
    too_few: bool
    age_days: int
    refresh_offered: bool


@dataclass(frozen=True, slots=True)
class MarketPanel:
    """The market panel of a role roadmap: its snapshot (None before the first one), the
    minimum sample, and whether the snapshot is missing, for another target domain, or
    without a target company named since (`new_companies`). Without a Tavily key
    (`search_on` false) nothing is searched: a setting, not a failure (#193)."""

    view: MarketView | None
    minimum: int
    minimum_is_default: bool
    needs_refresh: bool
    new_companies: bool = False
    search_on: bool = True


def _widening_words(snapshot: MarketSnapshot) -> str:
    target = snapshot.target_domain
    if snapshot.scope is SearchScope.DOMAIN_EXPERIENCE:
        return f"your domain experience ({snapshot.domain})"
    return f"the role alone ({target} gave too few posts)" if target else "the role alone"


def market_panel(
    roadmap: Roadmap,
    snapshot: MarketSnapshot | None,
    posts: Sequence[Post],
    minimum: int,
    rows: Sequence[GapItem],
    label: Callable[[SkillKey], str],
    today: date,
    *,
    searchable: bool,
    search_on: bool = True,
    new_companies: bool = False,
) -> MarketPanel | None:
    """The market panel, or None for a goal that is not searched: not a role, or a role
    with no template to name it. `posts` are the snapshot's, as `Roadmaps.market_posts`
    reads them."""
    if not searchable:
        return None
    default = roadmap.market_min_posts is None
    if snapshot is None:
        return MarketPanel(None, minimum, default, needs_refresh=True, search_on=search_on)
    required, nice = required_counts(posts), nice_counts(posts)
    shares = sorted(
        (
            SkillShare(
                item.skill,
                label(item.skill),
                required.get(item.skill, 0),
                nice.get(item.skill, 0),
                0,
            )
            for item in rows
        ),
        key=lambda share: (-share.count, share.label.casefold()),
    )
    shares = [replace(share, percent=percent(share.count, len(posts))) for share in shares]
    too_few = len(posts) < minimum
    notices: list[str] = []
    if too_few:
        notices.append(
            f"Only {len(posts)} posts were found, below your minimum of {minimum}, so the path"
            " keeps the template's priority."
        )
    if snapshot.widened:
        notices.append(
            f"Too few posts for {snapshot.target_domain}, so the search widened to"
            f" {_widening_words(snapshot)}."
        )
    age = (today - snapshot.taken_on).days
    view = MarketView(
        snapshot,
        list(posts),
        shares,
        not too_few,
        sample_explanation(len(posts), minimum),
        " ".join(notices) or None,
        too_few,
        age,
        age > STALE_AFTER_DAYS,
    )
    other_domain = domain_key(snapshot.target_domain or "") != domain_key(
        roadmap.target_domain or ""
    )
    return MarketPanel(
        view,
        minimum,
        default,
        other_domain or new_companies,
        new_companies=new_companies,
        search_on=search_on,
    )


@dataclass(frozen=True, slots=True)
class Notice:
    """The AI unavailable notice; `reason` is in words fit for the developer, if known.
    `stays` says that no further attempt will replace the standard text."""

    reason: str | None
    stays: str | None = None


def attempts_used_up(version: PathVersion) -> str:
    """What the developer reads once a version's enrichment attempts are spent."""
    tried = version.enrichment_attempts
    return (
        f"AI was tried {tried} time{'s' if tried != 1 else ''} for this path version,"
        " so its standard text stays until the path changes."
    )


def ai_notice(goal: Roadmap, version: PathVersion, stays: str | None = None) -> Notice | None:
    """The notice the page shows, or None: the goal's reason, only if the goal fell back to a
    template, followed by the version's, each once. A goal that fell back, or a version whose
    standard text `stays`, shows the notice even with no reason in hand."""
    goal_fell_back = goal.goal_source is GoalSource.FALLBACK
    goal_reason = goal.ai_unavailable_reason if goal_fell_back else None
    reasons = joined_reasons(goal_reason, version.ai_unavailable_reason)
    if not (goal_fell_back or reasons or stays):
        return None
    return Notice(reasons, stays)
