"""Import from GitHub: the skills a public username's repositories point at, and adding the
ones the developer confirms.

The application logic that the pages and the JSON API share. Nothing read from GitHub is
stored: a confirmed skill comes back from the client like a manual entry.
"""

from collections.abc import Collection, Iterable, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import StrEnum
from math import ceil

from fastapi.concurrency import run_in_threadpool
from sqlalchemy import case, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm.exc import StaleDataError
from sqlmodel import Session, col, or_, select

from app.domain.github_import import (
    DetectedSkill,
    FailureCause,
    Repo,
    detect_skills,
    partial_import_notice,
    refused_import_notice,
)
from app.domain.profile import SkillSource
from app.domain.skill_graph import SkillGraph, skill_name_key
from app.github import GitHubClient, GitHubError
from app.models import Account, Developer, ProfileSkill
from app.roadmaps import Roadmaps
from app.skill_profile import (
    ProfileError,
    ProfileRow,
    SkillRating,
    custom_skill_named,
    find_custom_skill,
    profile_rows,
    profile_skill_of,
)

MAX_CONFIRMED_SKILLS = 200
"""The skills one confirmation may hold: room for the whole skill graph and as many custom
skills. The page posts up to 4 fields for each, and a form may hold 1,000."""

INVALID_USERNAME = (
    "Enter a valid GitHub username: up to 39 letters, digits or single hyphens,"
    " not starting or ending with a hyphen."
)


@dataclass(frozen=True, slots=True)
class ImportScan:
    """The repositories read for a username. What could not be read, if anything, is said in
    the `notice`, with its `causes` (each once)."""

    repos: Sequence[Repo] = ()
    notice: str | None = None
    causes: tuple[FailureCause, ...] = ()


IMPORT_WINDOW = timedelta(hours=1)


class TooManyImports(Exception):
    """The developer has used their imports of this hour; the message is written for them."""

    def __init__(self, per_hour: int, wait: timedelta) -> None:
        self.wait_seconds = max(1, ceil(wait.total_seconds()))
        minutes = ceil(self.wait_seconds / 60)
        super().__init__(
            f"You can import from GitHub {_times(per_hour, 'time')} an hour. Try again in"
            f" {_times(minutes, 'minute')}, or add your skills by hand."
        )


def _times(count: int, unit: str) -> str:
    return f"{count} {unit}{'' if count == 1 else 's'}"


def _count_import(session: Session, developer: Developer, per_hour: int, now: datetime) -> None:
    """Count one import of a developer of the hosted site, or raise `TooManyImports`. One
    conditional UPDATE decides, so imports at the same time cannot pass the limit together."""
    since = col(Account.github_imports_since)
    is_over = or_(since.is_(None), since <= now - IMPORT_WINDOW)
    counted = session.exec(
        update(Account)
        .where(
            col(Account.developer_id) == developer.id,
            or_(is_over, col(Account.github_imports) < per_hour),
        )
        .values(
            github_imports=case((is_over, 1), else_=col(Account.github_imports) + 1),
            github_imports_since=case((is_over, now), else_=since),
        )
        .execution_options(synchronize_session=False)
    )
    if counted.rowcount != 1:
        began = session.exec(select(since).where(Account.developer_id == developer.id)).one()
        raise TooManyImports(per_hour, (began or now) + IMPORT_WINDOW - now)


def _begin_import(roadmaps: Roadmaps, per_hour: int | None, now: datetime) -> None:
    """Before the slow reading: count the import, and hold no connection meanwhile (D15)."""
    if per_hour is not None:
        _count_import(roadmaps.session, roadmaps.developer, per_hour, now)
    roadmaps.session.commit()


async def scan_github(
    roadmaps: Roadmaps, github: GitHubClient, username: str, *, per_hour: int | None, now: datetime
) -> ImportScan:
    """Read the public repositories of a valid `username` for the developer; a failure of
    GitHub is part of the result, never raised. `TooManyImports` when they had `per_hour`
    imports this hour already; None is no limit (local mode)."""
    await run_in_threadpool(_begin_import, roadmaps, per_hour, now)
    try:
        scan = await github.scan(username)
    except GitHubError as exc:
        notice = refused_import_notice(exc.cause, token_set=github.has_token)
        return ImportScan(notice=notice, causes=(exc.cause,))
    notice = partial_import_notice(
        scan.failures, repos_read=len(scan.repos), token_set=github.has_token
    )
    return ImportScan(scan.repos, notice, _once(scan.failures))


def _once(causes: Collection[FailureCause]) -> tuple[FailureCause, ...]:
    return tuple(cause for cause in FailureCause if cause in causes)


@dataclass(frozen=True, slots=True)
class DetectedRow:
    """A detected skill, beside the developer's own rating when the skill is already in
    their profile."""

    skill: DetectedSkill
    mine: ProfileRow | None = None


def detected_rows(roadmaps: Roadmaps, repos: Sequence[Repo]) -> list[DetectedRow]:
    """The skills detected in `repos`, each beside the developer's own rating if they have
    it."""
    rows = profile_rows(roadmaps.session, roadmaps.graph, roadmaps.developer)
    graph_rows = {row.skill_id: row for row in rows if not row.is_custom}
    custom_rows = {skill_name_key(row.label): row for row in rows if row.is_custom}
    return [
        DetectedRow(
            skill,
            custom_rows.get(skill_name_key(skill.name))
            if skill.skill_id is None
            else graph_rows.get(skill.skill_id),
        )
        for skill in detect_skills(repos, roadmaps.graph)
    ]


@dataclass(frozen=True, slots=True)
class Confirmation:
    """A detected skill, checked and ready to store: a graph skill's ID, or a custom skill's
    checked name. `add` puts it in the profile when it is new there; `replace` gives it this
    rating when it is there already."""

    rating: SkillRating
    skill_id: int | None = None
    custom_name: str = ""
    add: bool = True
    replace: bool = False


class Outcome(StrEnum):
    """What confirming a detected skill did."""

    ADDED = "added"
    REPLACED = "replaced"  # it was in the profile: it has the confirmed rating now
    KEPT = "kept"  # it was in the profile: its own rating stays


class ProfileChanged(ProfileError):
    """A concurrent request added or removed one of the skills: nothing was stored."""


def confirm_skills(
    roadmaps: Roadmaps, confirmations: Iterable[Confirmation]
) -> list[tuple[Outcome, int]]:
    """Store the confirmed skills in one transaction, then re-plan the active roadmap once,
    if anything changed: one path version. A skill already in the profile keeps its rating
    unless `replace` asks otherwise, and always its source (#28). A new one that is not to be
    added has no outcome. The outcomes come in the order given, each with the ID of its
    profile row."""
    session = roadmaps.session
    outcomes: dict[int, tuple[Outcome, ProfileSkill]] = {}
    try:
        for index, confirmed in sorted(
            enumerate(confirmations), key=lambda pair: _write_order(pair[1])
        ):
            owned = _owned(session, roadmaps.developer, confirmed)
            if owned is not None and not confirmed.replace:
                outcomes[index] = (Outcome.KEPT, owned)
            elif owned is not None:
                owned.sqlmodel_update(confirmed.rating.model_dump())
                outcomes[index] = (Outcome.REPLACED, owned)
            elif confirmed.add:
                added = _new_skill(session, roadmaps.graph, roadmaps.developer, confirmed)
                session.add(added)  # the next look-up finds it: a skill listed twice is added once
                outcomes[index] = (Outcome.ADDED, added)
        session.flush()  # gives the new rows their IDs
        stored = [(outcome, row.id or 0) for _, (outcome, row) in sorted(outcomes.items())]
        session.commit()
    except (IntegrityError, StaleDataError) as exc:
        session.rollback()
        raise ProfileChanged("Your profile changed meanwhile. Try again.") from exc
    if any(outcome is not Outcome.KEPT for outcome, _ in stored):
        roadmaps.replan_active()
    return stored


def _write_order(confirmed: Confirmation) -> tuple[bool, int, str]:
    """The one order skills are written in, whatever order they are listed in: on Postgres two
    confirmations of one developer in opposite orders would each wait for the other. Custom
    skills go by name, as for a free-text goal."""
    is_custom = confirmed.skill_id is None
    return is_custom, confirmed.skill_id or 0, skill_name_key(confirmed.custom_name)


def _owned(session: Session, developer: Developer, confirmed: Confirmation) -> ProfileSkill | None:
    """The profile row of the confirmed skill, when the developer already has it."""
    if confirmed.skill_id is not None:
        return profile_skill_of(session, developer, skill_id=confirmed.skill_id)
    custom = find_custom_skill(session, developer, confirmed.custom_name)
    if custom is None:
        return None
    return profile_skill_of(session, developer, custom_skill_id=custom.id)


def _new_skill(
    session: Session, graph: SkillGraph, developer: Developer, confirmed: Confirmation
) -> ProfileSkill:
    assert developer.id is not None  # a stored developer
    custom_id = (
        custom_skill_named(session, developer, graph, confirmed.custom_name).id
        if confirmed.skill_id is None
        else None
    )
    return ProfileSkill(
        developer_id=developer.id,
        skill_id=confirmed.skill_id,
        custom_skill_id=custom_id,
        source=SkillSource.GITHUB,
        **confirmed.rating.model_dump(),
    )
