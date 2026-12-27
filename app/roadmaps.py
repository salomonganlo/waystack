"""The roadmap module: one developer's roadmaps, planned, completed and activated.

`Roadmaps(session, graph, developer)` is bound to one developer. Its reads never write,
except `current_path`, which re-plans a stale path first (D5: others on their next view), and
the gap of a developer without the baseline skill, which adds it.
Its write methods (`current_path` when it re-plans, `replan_active`, `activate`,
`complete`) each commit their own transaction. `current_path`, `replan_active` and
`complete` roll it back on a lost race (D15); `activate` does not: its caller handles the
`IntegrityError` of a concurrent choice of the same goal template.

Callers commit their own pending writes first: a write method asserts on entry that the
session has nothing new or modified, so it never commits someone else's half-done work.
The assert sees only ORM state: Core writes (such as the insert-or-ignore of a custom
skill) must be committed too before calling a write method, since a lost race rolls back
the whole session.
"""

from collections.abc import Callable, Iterable, Mapping, Sequence
from datetime import UTC, date, datetime
from enum import StrEnum

import sqlalchemy as sa
from sqlalchemy import delete, func, literal, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import aliased
from sqlmodel import Session, col, select

from app.agent.market import MarketBrief
from app.agent.product_needs import NeedsBrief
from app.db import insert_into
from app.domain import gap as gap_rules
from app.domain.domains import domain_key
from app.domain.enrichment import EnrichmentState, TextSource
from app.domain.follow_ups import FollowUpAnswer
from app.domain.gap import (
    BASELINE_SKILL_NAME,
    CustomSkillRef,
    Gap,
    SkillKey,
    TargetSkill,
    compute_gap,
    with_baseline,
)
from app.domain.goal_templates import GoalTemplate
from app.domain.limits import Limits, too_many_steps
from app.domain.market import (
    DEFAULT_MINIMUM_SAMPLE,
    MarketCheck,
    MarketSuggestion,
    NewSkill,
    Post,
    market_suggestions,
    mention_counts,
    new_skill_demand,
    percent,
    skill_counts,
    weighted_order,
    with_candidates_resolved,
    with_company_suggestions,
)
from app.domain.path import StepStatus, plan_path
from app.domain.product_needs import (
    Need,
    NeedsView,
    PrioritySource,
    needs_ranking,
    needs_view,
    rank_weights,
    ranks,
)
from app.domain.profile import Level, SkillSource
from app.domain.progress import completed, raised_level
from app.domain.replan import ChangeReason, Shift, Shifts, path_length, replan
from app.domain.runway import refreshed_runway_end
from app.domain.skill_graph import SkillGraph, skill_name_key
from app.domain.target_companies import (
    MAX_TARGET_COMPANIES,
    TOO_MANY_COMPANIES,
    NamedCompany,
    company_key,
)
from app.models import (
    CustomSkill,
    Developer,
    DomainExperience,
    EvidenceSubmission,
    GapAdjustment,
    MarketSnapshot,
    PathChange,
    PathVersion,
    ProductNeeds,
    ProfileSkill,
    Roadmap,
    Step,
    TargetCompany,
)

DEFAULT_LIMITS = Limits()
PRIORITY_TRIES = 3
"""How often a priority answer is planned again when another request was first."""


class Refusal(StrEnum):
    """Why a step cannot be completed now. The words shown for it belong to the routes."""

    ALREADY_DONE = "already_done"  # the skill is done in the latest path version
    STALE_STEP = "stale_step"  # the step is from an earlier version, or lost a race


class Roadmaps:
    """The roadmap module for one developer."""

    def __init__(
        self,
        session: Session,
        graph: SkillGraph,
        developer: Developer,
        limits: Limits = DEFAULT_LIMITS,
    ) -> None:
        self.session = session
        self.graph = graph
        self.developer = developer
        self.limits = limits

    def active(self) -> Roadmap | None:
        """The developer's one active roadmap, if any."""
        return self.session.exec(
            select(Roadmap).where(Roadmap.developer_id == self.developer.id, col(Roadmap.is_active))
        ).first()

    def find(self, roadmap_id: int) -> Roadmap | None:
        """A roadmap of this developer; None for any other id, even one that exists."""
        roadmap = self.session.get(Roadmap, roadmap_id)
        if roadmap is None or roadmap.developer_id != self.developer.id:
            return None
        return roadmap

    def find_step(self, roadmap: Roadmap, step_id: int) -> Step | None:
        """A step of one of the roadmap's path versions; None for any other id."""
        return self.session.exec(
            select(Step)
            .join(PathVersion)
            .where(Step.id == step_id, PathVersion.roadmap_id == roadmap.id)
        ).first()

    def activate(self, roadmap: Roadmap) -> None:
        """Make `roadmap` (new or stored) the developer's one active roadmap. The others
        stay as they are, only inactive. An `IntegrityError` (a concurrent request opened the
        same goal template) is left to the caller, who rolls back."""
        self._expect_no_pending()
        self._lock(Developer, roadmap.developer_id)  # else two could both become the active one
        self.session.exec(
            update(Roadmap)
            .where(col(Roadmap.developer_id) == roadmap.developer_id, col(Roadmap.is_active))
            .values(is_active=False)
        )
        roadmap.is_active = True
        self.session.add(roadmap)
        self.session.commit()

    def set_runway(self, end: date | None, today: date) -> None:
        """Store the developer's runway end (None deletes it) and today as the day it was
        set (#131)."""
        self._expect_no_pending()
        self.developer.runway_end = end
        self.developer.runway_set_on = None if end is None else today
        self.session.add(self.developer)
        self.session.commit()

    def confirm_runway(self, today: date) -> None:
        """Start the runway's same duration again from today (#131). Without a runway, or
        one that ends by the day it was set, nothing changes."""
        set_on, end = self.developer.runway_set_on, self.developer.runway_end
        if set_on is not None and end is not None and end > set_on:
            self.set_runway(refreshed_runway_end(set_on, end, today), today)

    def replan_active(self) -> None:
        """Re-plan the active roadmap after a profile change; the others re-plan when next
        viewed."""
        self._expect_no_pending()
        if roadmap := self.active():
            self.current_path(roadmap)

    def version(self, roadmap: Roadmap, number: int) -> PathVersion | None:
        return self.session.exec(
            select(PathVersion).where(
                PathVersion.roadmap_id == roadmap.id, PathVersion.number == number
            )
        ).one_or_none()

    def version_numbers(self, roadmap: Roadmap) -> list[int]:
        """The numbers of the roadmap's path versions, latest first."""
        return list(
            self.session.exec(
                select(PathVersion.number)
                .where(PathVersion.roadmap_id == roadmap.id)
                .order_by(col(PathVersion.number).desc())
            ).all()
        )

    def attempts(self, roadmap: Roadmap) -> dict[SkillKey, list[EvidenceSubmission]]:
        """The roadmap's evidence attempts by skill, newest first."""
        attempts: dict[SkillKey, list[EvidenceSubmission]] = {}
        for attempt in self.session.exec(
            select(EvidenceSubmission)
            .where(EvidenceSubmission.roadmap_id == roadmap.id)
            .order_by(col(EvidenceSubmission.created_at).desc(), col(EvidenceSubmission.id).desc())
        ):
            attempts.setdefault(attempt.skill, []).append(attempt)
        return attempts

    def latest_version(self, roadmap: Roadmap) -> PathVersion | None:
        return self.session.exec(
            select(PathVersion)
            .where(PathVersion.roadmap_id == roadmap.id)
            .order_by(col(PathVersion.number).desc())
        ).first()

    def enrichment_state(self, version: PathVersion) -> EnrichmentState:
        """Where the version's enrichment stands now; running too while it must wait for an
        earlier version's."""
        waits = self.waits_for_earlier_version(version)
        return EnrichmentState.RUNNING if waits else self._own_enrichment_state(version)

    def waits_for_earlier_version(self, version: PathVersion) -> bool:
        """The version's enrichment could start, but a request still writes an earlier version
        of the same path: what that one writes is not paid for again (#261)."""
        if self._own_enrichment_state(version) is not EnrichmentState.OPEN:
            return False
        running = select(PathVersion.id).where(
            PathVersion.roadmap_id == version.roadmap_id,
            col(PathVersion.number) < version.number,
            col(PathVersion.enrichment_claimed_until) > datetime.now(UTC),
        )
        return self.session.exec(running).first() is not None

    def _own_enrichment_state(self, version: PathVersion) -> EnrichmentState:
        return version.enrichment_state(datetime.now(UTC), self.limits.enrichment_attempts)

    def claim_enrichment(self, version: PathVersion, *, counted: bool = True) -> int | None:
        """May the paid calls of the version's next enrichment attempt run? This is the one
        check before them: the attempt's number, or None when the attempts are used up,
        another request holds a version of this path, or the path has a later version (the
        one the page shows).

        One conditional UPDATE counts the attempt and claims the version, so of requests at
        the same time one gets it; the roadmap's row is locked, so that also holds for
        requests for two versions. The claim ends with `end_enrichment_claim`, or by itself
        after the lease: a request that died blocks nothing for longer. An attempt that can
        reach no paid service is claimed but not `counted`: without any key, page loads
        leave the attempts for when one is set."""
        self._expect_no_pending()
        now, read = datetime.now(UTC), version.enrichment_attempts
        attempt = read + 1 if counted else read
        other = aliased(PathVersion)
        self._lock(Roadmap, version.roadmap_id)
        claimed = self.session.exec(
            update(PathVersion)
            .where(
                col(PathVersion.id) == version.id,
                col(PathVersion.enrichment_attempts) == read,
                col(PathVersion.enrichment_attempts) < self.limits.enrichment_attempts,
                ~sa.exists().where(
                    col(other.roadmap_id) == version.roadmap_id,
                    sa.or_(
                        col(other.number) > version.number,
                        col(other.enrichment_claimed_until) > now,  # this version's included
                    ),
                ),
            )
            .values(
                enrichment_attempts=attempt,
                enrichment_claimed_until=now + self.limits.enrichment_lease,
            )
            .execution_options(synchronize_session=False)  # the commit expires the row
        )
        self.session.commit()
        return attempt if claimed.rowcount == 1 else None

    def carry_enrichment(self, version: PathVersion) -> None:
        """Give each step of the version what earlier versions have for the same step (same
        skill and levels) by now: an enrichment may have ended after this version was planned.
        What the AI made wins, the newest first; a fallback kept for good comes from the
        version just before only, as in a re-plan: an older one may be asked for again. The
        caller commits."""
        from_ai = TextSource.AI
        earlier = self.session.exec(
            select(Step, PathVersion.number)
            .join(PathVersion)
            .where(
                PathVersion.roadmap_id == version.roadmap_id,
                col(PathVersion.number) < version.number,
                sa.or_(
                    col(Step.text_source) == from_ai,
                    col(Step.resources_source) == from_ai,
                    col(PathVersion.number) == version.number - 1,
                ),
            )
            .order_by(col(PathVersion.number).desc())
        ).all()
        for step in version.steps:
            same = [(before, number) for before, number in earlier if before.work == step.work]
            for before, _ in same:
                step.carry_enrichment(before, only_from_ai=True)
            for before, number in same:
                if number == version.number - 1:
                    step.carry_enrichment(before)

    def end_enrichment_claim(self, version_id: int, attempt: int, *, counted: bool = True) -> bool:
        """End the claim of `attempt`, in the transaction that stores its answer (the caller
        commits). False when a later attempt has taken the version: that one's answer counts.
        `counted` false gives the attempt back: nothing was paid for."""
        ended = self.session.exec(
            update(PathVersion)
            .where(
                col(PathVersion.id) == version_id,
                col(PathVersion.enrichment_attempts) == attempt,
            )
            .values(
                enrichment_claimed_until=None,
                enrichment_attempts=attempt if counted else attempt - 1,
            )
            .execution_options(synchronize_session=False)  # the row is expired already
        )
        return ended.rowcount == 1

    def adjustments(self, roadmap: Roadmap) -> list[GapAdjustment]:
        """The roadmap's gap adjustments in creation order."""
        return list(
            self.session.exec(
                select(GapAdjustment)
                .where(GapAdjustment.roadmap_id == roadmap.id)
                .order_by(col(GapAdjustment.created_at), col(GapAdjustment.id))
            ).all()
        )

    def add_adjustment(self, roadmap: Roadmap, adjustment: gap_rules.GapAdjustment) -> str | None:
        """Store a gap adjustment of the roadmap, or say why not (nothing is then stored,
        a custom skill just made for it included): it would grow the path past its limit."""
        assert roadmap.id is not None  # a stored roadmap
        row = GapAdjustment.storing(roadmap.id, adjustment)
        return self._change_gap(roadmap, lambda: self.session.add(row))

    def undo_adjustment(self, roadmap: Roadmap, adjustment: GapAdjustment) -> str | None:
        """Undo one of the roadmap's gap adjustments, or say why not: undoing an exclusion
        brings its steps back, which may be past the path's limit."""
        return self._change_gap(roadmap, lambda: self.session.delete(adjustment))

    def _change_gap(self, roadmap: Roadmap, change: Callable[[], None]) -> str | None:
        """Make the `change` unless the path would grow past the limit: a change that adds no
        step is fine even above it. Counted after the change, with the roadmap's row locked
        (SQLite has one writer at a time anyway), so two changes at once cannot both pass."""
        self._baseline_skill()  # made if missing: before the lock, as a view does, or they deadlock
        self.session.refresh(roadmap, with_for_update=True)
        latest = self.latest_version(roadmap)
        previous = [step.as_version_step() for step in latest.steps] if latest else []
        before = path_length(previous, self.gap(roadmap))
        change()
        self.session.flush()
        after = path_length(previous, self.gap(roadmap))
        if after > max(before, self.limits.path_steps):
            self.session.rollback()
            return too_many_steps(self.limits.path_steps)
        self.session.commit()
        return None

    def profile_levels(self) -> dict[SkillKey, Level]:
        profile_skills = self.session.exec(
            select(ProfileSkill).where(ProfileSkill.developer_id == self.developer.id)
        ).all()
        return {ps.skill: ps.level for ps in profile_skills}

    def gap(self, roadmap: Roadmap, adjustments: Sequence[GapAdjustment] | None = None) -> Gap:
        """The roadmap's gap now: its targets against the profile, after its adjustments."""
        if adjustments is None:
            adjustments = self.adjustments(roadmap)
        targets = self.goal_targets(roadmap)  # the baseline joins the ranking
        if (weights := self._priority_weights(roadmap, targets)) is not None:
            targets = weighted_order(targets, weights)
        return compute_gap(
            targets,
            self.profile_levels(),
            self.graph,
            [adjustment.as_adjustment() for adjustment in adjustments],
            mandatory=[self._baseline_skill()],
        )

    def market_snapshot(self, roadmap: Roadmap) -> MarketSnapshot | None:
        """The roadmap's market snapshot, if one was taken: what every re-plan reads."""
        return self.session.exec(
            select(MarketSnapshot).where(MarketSnapshot.roadmap_id == roadmap.id)
        ).first()

    def market_suggestions(
        self, roadmap: Roadmap, gap: Gap, companies: Iterable[TargetCompany]
    ) -> list[MarketSuggestion]:
        """Skills outside the goal that its market snapshot's posts often name, or that the
        posts of its target `companies` ask for (#111). Any snapshot counts, even one below
        the minimum sample (D30); the snapshot's search already widened to the developer's
        domain experience when the target domain was too thin."""
        snapshot = self.market_snapshot(roadmap)
        if snapshot is None:
            return []
        posts = self.market_posts(snapshot)
        new = new_skill_demand(posts)
        known = self._known_skills(gap)
        demand = {**skill_counts(posts), **new.demand}
        mentions = {**mention_counts(posts), **new.mentions}
        return with_company_suggestions(
            market_suggestions(demand, mentions, len(posts), known),
            snapshot.searched_company_groups(companies),
            demand,
            mentions,
            len(posts),
            known,
        )

    def market_posts(self, snapshot: MarketSnapshot) -> list[Post]:
        """The snapshot's kept posts as every demand reads them: order, shares, shifts and
        suggestions (#156)."""
        return self._resolved(snapshot.kept_posts())

    def _resolved(self, posts: Iterable[Post]) -> list[Post]:
        """`posts` with each candidate that names a skill the developer has stored, or a graph
        skill, counted as that skill."""
        posts = list(posts)
        names = (name for post in posts for name in (*post.candidates, *post.nice_candidates))
        return with_candidates_resolved(posts, self._skills_by_name_key(names))

    def _skills_by_name_key(self, names: Iterable[str]) -> dict[str, SkillKey]:
        """The graph skills and the developer's custom skills that `names` name, by
        `skill_name_key`. A graph skill wins a clash: a custom skill never takes a graph
        skill's name (D14)."""
        keys = {skill_name_key(name) for name in names}
        found: dict[str, SkillKey] = {
            key: skill.id for key in keys if (skill := self.graph.find_by_name(key))
        }
        for custom_id, key in self.session.exec(
            select(CustomSkill.id, CustomSkill.name_key).where(
                CustomSkill.developer_id == self.developer.id, col(CustomSkill.name_key).in_(keys)
            )
        ):
            if custom_id is not None:
                found.setdefault(key, CustomSkillRef(custom_id))
        return found

    def target_companies(self, roadmap: Roadmap) -> list[TargetCompany]:
        """The roadmap's target companies, in the order they were added."""
        return list(
            self.session.exec(
                select(TargetCompany)
                .where(col(TargetCompany.roadmap_id) == roadmap.id)
                .order_by(col(TargetCompany.id))
            )
        )

    def add_target_company(
        self, roadmap: Roadmap, name: str, domain: str | None, board: str | None = None
    ) -> str | None:
        """Name a target company (a checked name, domain and job-board key), or say why
        not: a sixth is refused. A company already named, in any spelling, is kept as it is.
        The limit is checked inside the insert, under the roadmap's lock: of two adds at once,
        at most five stand."""
        key, roadmap_id = company_key(name), roadmap.id
        self._lock(Roadmap, roadmap_id)
        named = select(func.count()).where(col(TargetCompany.roadmap_id) == roadmap.id)
        added = self.session.exec(
            insert_into(self.session, TargetCompany)
            .from_select(
                ["roadmap_id", "name", "name_key", "domain", "board"],
                sa.select(  # sqlmodel's `select` takes at most four columns
                    literal(roadmap_id),
                    literal(name),
                    literal(key),
                    literal(domain),
                    literal(board),
                ).where(named.scalar_subquery() < MAX_TARGET_COMPANIES),
            )
            .on_conflict_do_nothing(
                index_elements=[col(TargetCompany.roadmap_id), col(TargetCompany.name_key)]
            )
        )
        self.session.commit()
        if added.rowcount == 1:
            return None
        already = select(TargetCompany.id).where(
            TargetCompany.roadmap_id == roadmap_id, TargetCompany.name_key == key
        )
        return None if self.session.exec(already).first() else TOO_MANY_COMPANIES

    def remove_target_company(self, roadmap: Roadmap, company_id: int) -> bool:
        """Remove one of the roadmap's target companies, and its posts from the market
        snapshot: named again, it is new and searched again. False when it has no such one, or
        another removal took it first: the delete is one conditional statement."""
        self._lock(Roadmap, roadmap.id)  # the snapshot is read, then written
        removed = self.session.exec(
            delete(TargetCompany)
            .where(col(TargetCompany.id) == company_id, col(TargetCompany.roadmap_id) == roadmap.id)
            .returning(col(TargetCompany.name_key))
        ).scalar_one_or_none()
        if removed is None:
            self.session.rollback()
            return False
        snapshot = self.market_snapshot(roadmap)
        if snapshot is not None and snapshot.company_posts:
            snapshot.company_posts = [
                group
                for group in snapshot.company_posts
                if company_key(group["company"]) != removed
            ]
            self.session.add(snapshot)
        self.session.commit()
        return True

    def market_minimum(self, roadmap: Roadmap) -> int:
        """Fewest kept posts for the market to order the path."""
        return roadmap.market_min_posts or DEFAULT_MINIMUM_SAMPLE

    def market_role(self, roadmap: Roadmap, templates: Mapping[str, GoalTemplate]) -> str | None:
        """The role a market check searches: the name of the roadmap's goal template, never
        the developer's own typed sentence. None when the goal is not ordered by market
        demand (a project, or a new stack to build), or has no template (it is then not
        searched, and keeps the template-free order)."""
        template = templates.get(roadmap.template_id or "")
        if roadmap.priority_source is not PrioritySource.MARKET_DEMAND or template is None:
            return None
        return template.name

    def market_brief(
        self, roadmap: Roadmap, templates: Mapping[str, GoalTemplate]
    ) -> MarketBrief | None:
        """What a market check asks about, or None when the goal has no role to search."""
        role = self.market_role(roadmap, templates)
        if role is None:
            return None
        experience = self.session.exec(
            select(DomainExperience.domain)
            .where(DomainExperience.developer_id == self.developer.id)
            .order_by(col(DomainExperience.years).desc(), col(DomainExperience.domain_key))
        ).first()
        return MarketBrief(
            role=role,
            target_domain=roadmap.target_domain,
            experience_domain=experience,
            minimum=self.market_minimum(roadmap),
            skill_names=self.skill_names(),
            companies=tuple(company.named() for company in self.target_companies(roadmap)),
        )

    def skill_names(self) -> dict[SkillKey, str]:
        """Every skill the developer can know by name: the graph's, and their own custom skills
        (the baseline skill among them), for matching what an LLM names."""
        names: dict[SkillKey, str] = {skill.id: skill.name for skill in self.graph}
        names |= {
            CustomSkillRef(custom_id): name
            for custom_id, name in self.session.exec(
                select(CustomSkill.id, CustomSkill.name).where(
                    CustomSkill.developer_id == self.developer.id
                )
            )
            if custom_id is not None
        }
        return names

    def goal_targets(self, roadmap: Roadmap) -> list[TargetSkill]:
        """The roadmap's target skills, the baseline skill included, in the template's
        priority: what a priority source orders."""
        targets = [TargetSkill(t.skill, t.level, t.priority) for t in roadmap.targets]
        return with_baseline(targets, self._baseline_skill())

    def product_needs_view(self, roadmap: Roadmap, gap: Gap) -> NeedsView | None:
        """The product needs panel's data, or None when the roadmap is not ordered by
        product needs. A new name that a skill has since been stored under counts as that
        skill (as market candidates do, D38)."""
        if roadmap.priority_source is not PrioritySource.PRODUCT_NEEDS:
            return None
        stored = self.product_needs(roadmap)
        needs = stored.ranked() if stored else []
        found = self._skills_by_name_key(n.name for n in needs if isinstance(n, NewSkill))
        resolved = [
            found.get(skill_name_key(need.name), need) if isinstance(need, NewSkill) else need
            for need in needs
        ]
        return needs_view(
            roadmap.description,
            stored.description if stored else None,
            list(dict.fromkeys(resolved)),
            [target.skill_id for target in self.goal_targets(roadmap)],
            self._known_skills(gap),
        )

    def needs_brief(self, roadmap: Roadmap) -> NeedsBrief | None:
        """What a product needs ranking asks about, or None when the roadmap is not ordered
        by product needs (it is then not asked)."""
        if roadmap.priority_source is not PrioritySource.PRODUCT_NEEDS:
            return None
        return NeedsBrief(
            description=roadmap.description,
            follow_ups=tuple(FollowUpAnswer(f.question, f.answer) for f in roadmap.follow_ups),
            targets=tuple(target.skill_id for target in self.goal_targets(roadmap)),
            skill_names=self.skill_names(),
        )

    def product_needs(self, roadmap: Roadmap) -> ProductNeeds | None:
        """The roadmap's product needs, if ranked: what every re-plan reads."""
        return self.session.exec(
            select(ProductNeeds).where(ProductNeeds.roadmap_id == roadmap.id)
        ).first()

    def store_product_needs(
        self, roadmap: Roadmap, description: str, needs: Sequence[Need], today: date
    ) -> PathVersion:
        """Replace the roadmap's product needs with `needs`, ranked for `description`, and
        re-plan against them: the new path version says, for each step kept, how its rank
        moved, and that the project description changed when it did. A ranking of a description
        that is no longer the roadmap's is dropped (#289). Concurrent refreshes for the same
        one both store: the last write stands."""
        targets = [target.skill_id for target in self.goal_targets(roadmap)]
        before = self.product_needs(roadmap)  # read now: the store below expires it
        was = ranks(needs_ranking(before.ranked(), targets) if before else [])
        now = ranks(needs_ranking(needs, targets))
        changed = before is not None and before.description != description
        assert roadmap.id is not None  # a stored roadmap
        return self._store_priority(
            roadmap,
            ProductNeeds.storing(roadmap.id, today, description, needs),
            ChangeReason.DESCRIPTION if changed else ChangeReason.NEEDS,
            lambda skill: Shift(was.get(skill), now.get(skill)),
            still_asked=lambda: roadmap.description == description,
        )

    def store_market(
        self, roadmap: Roadmap, brief: MarketBrief, check: MarketCheck, today: date
    ) -> PathVersion:
        """Replace the roadmap's market snapshot with `check`, the answer to `brief`, and
        re-plan against it: the new path version says, for each step kept, how its share of
        posts moved. A check of a target domain that is no longer the roadmap's is dropped
        (#289). Concurrent refreshes for the same one both store: the last write stands. Only
        the companies still named as they were searched keep their posts: one removed during
        the check is not searched yet when named again."""
        before = self.market_snapshot(roadmap)  # read now: the store below expires it
        earlier = skill_counts(self.market_posts(before)) if before else None
        earlier_posts = len(before.posts) if before else 0
        counts = skill_counts(self._resolved(check.posts))

        def shift(skill: SkillKey) -> Shift | None:
            after = percent(counts.get(skill, 0), len(check.posts))
            was = None if earlier is None else percent(earlier.get(skill, 0), earlier_posts)
            return None if was is None and after == 0 else Shift(was, after)

        roadmap_id = roadmap.id
        assert roadmap_id is not None  # a stored roadmap
        snapshot = MarketSnapshot.storing(roadmap_id, today, brief.target_domain, check)
        searched = domain_key(brief.target_domain or "")
        return self._store_priority(
            roadmap,
            snapshot,
            ChangeReason.MARKET,
            shift,
            still_asked=lambda: domain_key(roadmap.target_domain or "") == searched,
            before_commit=lambda: self._keep_named_company_posts(snapshot, brief.companies),
        )

    def _keep_named_company_posts(
        self, snapshot: MarketSnapshot, searched: Iterable[NamedCompany]
    ) -> None:
        """Drop from the `snapshot` just written the posts of companies no longer named as they
        were `searched`: removed, or named again with another job board (#170). Read inside the
        snapshot's write transaction, so no change commits in between. A group names its
        company: it is found by its name key, as the page finds it."""
        match_keys = {company_key(company.name): company.key for company in searched}
        named = {
            name_key
            for name_key, board in self.session.exec(
                select(TargetCompany.name_key, TargetCompany.board).where(
                    TargetCompany.roadmap_id == snapshot.roadmap_id
                )
            )
            if match_keys.get(name_key) == (board or name_key)
        }
        groups = snapshot.company_posts or []
        kept = [group for group in groups if company_key(group["company"]) in named]
        if kept != groups:
            self.session.exec(
                update(MarketSnapshot)
                .where(col(MarketSnapshot.roadmap_id) == snapshot.roadmap_id)
                .values(company_posts=kept)
            )

    def _store_priority(
        self,
        roadmap: Roadmap,
        row: MarketSnapshot | ProductNeeds,
        reason: ChangeReason,
        shift: Callable[[SkillKey], Shift | None],
        *,
        still_asked: Callable[[], bool],
        before_commit: Callable[[], None] = lambda: None,
    ) -> PathVersion:
        """Replace the roadmap's one row of `row`'s table (a market snapshot or its product
        needs) and re-plan against it: each step kept whose `shift` moved says so, for
        `reason`. ON CONFLICT DO UPDATE on the roadmap's one row: of two refreshes at once,
        the last to write stands, and neither fails.

        The answer took seconds, and the roadmap may ask about something else by now: unless
        it is `still_asked`, nothing is stored (#289). That is checked, and `before_commit`
        runs, in the write's transaction, right after it: no change of the roadmap commits in
        between, on SQLite because the write has begun, on Postgres because of the lock.

        The answer and its path version are committed together: a page that re-planned between
        the two would leave the reasons out. When another request stores the next version
        first, both are written again on top of it."""
        self._expect_no_pending()
        table = type(row)
        values = row.model_dump(exclude={"id"})

        def write() -> bool:
            """Write the row, not committed yet; False when it is no longer asked about."""
            self._baseline_skill()  # made if missing: before the lock, as a view does
            self._lock(Roadmap, roadmap.id)  # a company removed at once is seen, or waits
            self.session.exec(
                insert_into(self.session, table)
                .values(**values)
                .on_conflict_do_update(index_elements=[col(table.roadmap_id)], set_=values)
            )
            self.session.expire_all()  # the answer read before this one is the old one
            self.session.refresh(roadmap)
            if not still_asked():
                self.session.rollback()
                return False
            before_commit()
            return True

        def shifts(gap: Gap) -> Shifts:
            moved = {
                item.skill: shifted
                for item in gap.items
                if (shifted := shift(item.skill)) is not None and shifted.before != shifted.after
            }
            return Shifts(reason, moved)

        for _ in range(PRIORITY_TRIES):
            if not write():
                return self.current_path(roadmap)
            if version := self._planned_now(roadmap, shifts):
                self.session.commit()  # the answer alone, when it changes nothing in the path
                return version
        if write():  # others were first each time: the answer was paid for, so keep it anyway
            self.session.commit()
        return self.current_path(roadmap)

    def _known_skills(self, gap: Gap) -> set[SkillKey]:
        """What a suggestion never offers: the goal's skills, the ones the developer
        excluded, and the ones already in their profile."""
        known = {item.skill for item in (*gap.items, *gap.covered)}
        return known | {*gap.excluded, *self.profile_levels()}

    def _baseline_skill(self) -> CustomSkillRef:
        """The developer's baseline custom skill, stored with the developer (D59). One who was
        stored without it gets it here; it stays once the caller commits."""
        key = skill_name_key(BASELINE_SKILL_NAME)
        stored = select(CustomSkill.id).where(
            CustomSkill.developer_id == self.developer.id, CustomSkill.name_key == key
        )
        baseline_id = self.session.exec(stored).one_or_none()
        if baseline_id is None:
            self.session.exec(
                insert_into(self.session, CustomSkill)
                .values(developer_id=self.developer.id, name=BASELINE_SKILL_NAME, name_key=key)
                .on_conflict_do_nothing()  # another request may be making it too
            )
            baseline_id = self.session.exec(stored).one()
        assert baseline_id is not None  # a stored row
        return CustomSkillRef(baseline_id)

    def _priority_weights(
        self, roadmap: Roadmap, targets: Iterable[TargetSkill]
    ) -> dict[SkillKey, float] | None:
        """The weights the roadmap's priority source gives its targets, else None: the
        template's priority. Market demand: posts naming each skill, once the snapshot kept
        at least the minimum. Product needs: the ranked targets, once ranked."""
        match roadmap.priority_source:
            case PrioritySource.MARKET_DEMAND:
                snapshot = self.market_snapshot(roadmap)
                if snapshot is None or len(snapshot.posts) < self.market_minimum(roadmap):
                    return None
                return skill_counts(self.market_posts(snapshot))
            case PrioritySource.PRODUCT_NEEDS:
                needs = self.product_needs(roadmap)
                targets_ranked = needs_ranking(
                    needs.ranked() if needs else [], (t.skill_id for t in targets)
                )
                return rank_weights(targets_ranked) if targets_ranked else None

    def _planned_now(
        self, roadmap: Roadmap, shifts: Callable[[Gap], Shifts] | None = None
    ) -> PathVersion | None:
        """The latest path version, re-planned first against the gap now; None, with the session
        rolled back, when a concurrent request stored the next version first. `shifts` is how a
        priority refresh (market demand or product needs) moved the gap's skills.

        The version is read before the gap: a change that commits in between, with a version
        of its own, is then newer than the plan, which is dropped instead of undoing it."""
        latest = self.latest_version(roadmap)
        gap = self.gap(roadmap)
        return self._replanned(
            roadmap, gap, based_on=latest, shifts=shifts(gap) if shifts else None
        )

    def current_path(self, roadmap: Roadmap) -> PathVersion:
        """The roadmap's latest path version, re-planned first against its gap now."""
        self._expect_no_pending()
        version = self._planned_now(roadmap)
        if version is None:  # a concurrent request stored the next version first: use theirs
            version = self.latest_version(roadmap)
            assert version is not None  # stored by that request
        return version

    def can_complete(self, step: Step) -> Refusal | None:
        """Why `step` cannot be completed now, or None when it is a pending step of its
        roadmap's latest path version."""
        roadmap = self._roadmap_of(step)
        return self._refusal(roadmap, step) or (Refusal.ALREADY_DONE if step.is_done else None)

    def complete(self, step: Step, how: StepStatus) -> Refusal | None:
        """Complete `step` `how` (a "done" review, or self-reported): raise its skill's
        level and re-plan into the next path version, with the step checked against the
        latest version inside the write. None once done (or done already); otherwise why
        not, with nothing changed."""
        self._expect_no_pending()
        roadmap = self._roadmap_of(step)
        latest = self.latest_version(roadmap)
        if latest is None or step.path_version_id != latest.id:
            return self._refusal(roadmap, step)
        if step.is_done or self._complete(roadmap, latest, step, how):
            return None
        return self._refusal(roadmap, step) or Refusal.STALE_STEP  # lost a race

    def _expect_no_pending(self) -> None:
        """A write method commits its own transaction: it must not commit the caller's."""
        assert not (self.session.new or self.session.dirty), (
            "commit or roll back pending changes before calling a Roadmaps write method"
        )

    def _lock(self, table: type[Developer] | type[Roadmap], row_id: int | None) -> None:
        """Make other writers that lock this row wait until this transaction ends: on Postgres
        two transactions write side by side, each on what it read before the other committed.
        The next statement reads what the last holder wrote. SQLite has one writer at a time
        and leaves the clause out. `key_share` lets inserts that only refer to the row pass."""
        self.session.exec(
            select(table.id).where(col(table.id) == row_id).with_for_update(key_share=True)
        ).first()

    def _roadmap_of(self, step: Step) -> Roadmap:
        version = self.session.get_one(PathVersion, step.path_version_id)
        return self.session.get_one(Roadmap, version.roadmap_id)

    def _refusal(self, roadmap: Roadmap, step: Step) -> Refusal | None:
        """Why the step is not in the latest path version (done there already, or from an
        earlier version); None when it is."""
        latest = self.latest_version(roadmap)
        if latest is not None and step.path_version_id == latest.id:
            return None
        return Refusal.ALREADY_DONE if self._done_in(latest, step) else Refusal.STALE_STEP

    @staticmethod
    def _done_in(latest: PathVersion | None, step: Step) -> bool:
        """The latest version has the step's skill done, at its target level or above."""
        return latest is not None and any(
            done.is_done
            and done.skill == step.skill
            and done.target_level.rank >= step.target_level.rank
            for done in latest.steps
        )

    def _complete(self, roadmap: Roadmap, latest: PathVersion, step: Step, how: StepStatus) -> bool:
        """Raise the step's level and store the next version with the step done `how`;
        False, with the session rolled back (the level raise too), when a concurrent
        request wrote a newer version or the same profile skill since `latest` was
        checked."""
        try:
            self._raise_profile_level(step)
            gap = self.gap(roadmap)  # flushes the raise
        except IntegrityError:  # a concurrent completion added the skill to the profile first
            self.session.rollback()
            return False
        done = {step.position: completed(step.status, how)}
        return self._replanned(roadmap, gap, based_on=latest, done=done) is not None

    def _raise_profile_level(self, step: Step) -> None:
        """Raise the step's skill in the profile to its target level, adding it if
        missing; a higher level, the years and the source of an existing skill are kept."""
        assert self.developer.id is not None  # a stored developer
        same_skill = (
            col(ProfileSkill.skill_id) == step.skill_id
            if step.skill_id is not None
            else col(ProfileSkill.custom_skill_id) == step.custom_skill_id
        )
        profile_skill = self.session.exec(
            select(ProfileSkill).where(ProfileSkill.developer_id == self.developer.id, same_skill)
        ).first()
        if profile_skill is None:
            profile_skill = ProfileSkill(
                developer_id=self.developer.id,
                skill_id=step.skill_id,
                custom_skill_id=step.custom_skill_id,
                level=step.target_level,
                years=0,
                source=SkillSource.PROGRESS,
            )
        else:
            profile_skill.level = raised_level(profile_skill.level, step.target_level)
        self.session.add(profile_skill)

    def _replanned(
        self,
        roadmap: Roadmap,
        gap: Gap,
        *,
        based_on: PathVersion | None,
        done: Mapping[int, StepStatus] | None = None,
        shifts: Shifts | None = None,
    ) -> PathVersion | None:
        """Re-plan the roadmap against `gap`, with the latest version's steps at the
        positions in `done` completed now: the new path version, stored with its path diff,
        or the latest one when nothing changed. Version 1 is made on first use.

        None, with the session rolled back, when the latest version is no longer
        `based_on` (read before `gap`; None when there was none) or a concurrent request stored
        the next version first: the unique version number is the check, so whichever commits
        first wins and the other was planned from a stale version.
        """
        session = self.session
        assert roadmap.id is not None  # a stored roadmap
        planned = plan_path(
            gap,
            self.graph,
            self._custom_names(item.skill for item in gap.items),
            hours_per_week=roadmap.hours_per_week,
        )
        latest = self.latest_version(roadmap)
        if (latest and latest.id) != (based_on and based_on.id):
            session.rollback()
            return None
        if latest is None:
            version = PathVersion(
                roadmap_id=roadmap.id, number=1, steps=[Step.planned(step) for step in planned]
            )
        else:
            previous = [step.as_version_step() for step in latest.steps]
            result = replan(previous, planned, gap, self.graph, done=done, shifts=shifts)
            if result is None:
                return latest
            before = {step.work: step for step in latest.steps}
            steps = [Step.planned(step.planned, step.status) for step in result.steps]
            for step in steps:
                if carried := before.get(step.work):
                    step.carry_enrichment(carried)
            version = PathVersion(
                roadmap_id=roadmap.id,
                number=latest.number + 1,
                steps=steps,
                changes=[
                    PathChange.storing(position, change)
                    for position, change in enumerate(result.changes, start=1)
                ],
            )
        session.add(version)
        try:
            session.commit()
        except IntegrityError:
            session.rollback()
            return None
        session.refresh(version)
        return version

    def labeller(self, skills: Iterable[SkillKey]) -> Callable[[SkillKey], str]:
        """Names `skills`: a graph skill with its parent path, a custom skill by its name."""
        custom_names = self._custom_names(skills)

        def label(skill: SkillKey) -> str:
            if isinstance(skill, CustomSkillRef):
                return custom_names[skill]
            return self.graph.path_label(skill)

        return label

    def skill_label(self, step: Step) -> str:
        """The step's skill name: a graph skill with its parent path, or a custom skill."""
        return self.labeller([step.skill])(step.skill)

    def _custom_names(self, skills: Iterable[SkillKey]) -> dict[CustomSkillRef, str]:
        """The names of the developer's custom skills among `skills`, read in one query."""
        custom_ids = {skill.id for skill in skills if isinstance(skill, CustomSkillRef)}
        return {
            CustomSkillRef(custom_skill_id): name
            for custom_skill_id, name in self.session.exec(
                select(CustomSkill.id, CustomSkill.name).where(
                    CustomSkill.developer_id == self.developer.id,
                    col(CustomSkill.id).in_(custom_ids),
                )
            ).all()
            if custom_skill_id is not None
        }
