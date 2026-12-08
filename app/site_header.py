"""The header of every signed-in page (#186): the developer, the nav, the active roadmap
with its next step, and the deadline chip. Built on each render from stored data, never
stored itself."""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date
from enum import StrEnum

from app.domain.progress import next_step
from app.models import Developer, Roadmap, Step
from app.roadmap_page import path_forecast, roadmap_deadline
from app.roadmaps import Roadmaps


class NavItem(StrEnum):
    """A nav item a page can be: marked `aria-current="page"` there."""

    ROADMAP = "roadmap"
    PROFILE = "profile"
    SKILL_MAP = "skill-map"


@dataclass(frozen=True, slots=True)
class ActiveHeader:
    """The active roadmap with its next step's label (None when every step is done or it
    was never planned)."""

    roadmap: Roadmap
    next_label: str | None


@dataclass(frozen=True, slots=True)
class DeadlineChip:
    """With an active roadmap, its learning deadline and whether its path ends by it
    (`on_track`); without one, the runway's end (`on_track` None)."""

    date: date
    weeks_left: int
    on_track: bool | None
    link: str


@dataclass(frozen=True, slots=True)
class SiteHeader:
    developer: Developer
    active: ActiveHeader | None
    chip: DeadlineChip | None
    current: NavItem | None
    has_skills: bool  # the skill map is linked once the profile has a skill


def _weeks_left(until: date, today: date) -> int:
    return max(0, (until - today).days // 7)


def deadline_chip(
    developer: Developer, active: Roadmap | None, steps: Sequence[Step], today: date
) -> DeadlineChip | None:
    """The chip for a developer with a runway (else None). The active roadmap's on track
    or behind is the roadmap page's own check, on its latest path version's `steps`."""
    if developer.runway_end is None:
        return None
    if active is None:
        end = developer.runway_end
        return DeadlineChip(end, _weeks_left(end, today), None, "/profile?open=runway#runway")
    deadline = roadmap_deadline(developer, active, steps, today)
    assert deadline.date is not None  # a runway always gives a learning deadline
    on_track = path_forecast(active, steps, today, deadline.date).on_track
    assert on_track is not None
    return DeadlineChip(
        deadline.date,
        _weeks_left(deadline.date, today),
        on_track,
        f"/roadmaps/{active.id}#learning-deadline",
    )


def site_header(
    roadmaps: Roadmaps, today: date, current: NavItem | None = None
) -> dict[str, SiteHeader]:
    """Context for the header, with the active roadmap's next step and deadline as last
    planned; `current` is the nav item the page is."""
    roadmap = roadmaps.active()
    latest = roadmaps.latest_version(roadmap) if roadmap else None
    steps = latest.steps if latest else []
    active = None
    if roadmap is not None:
        upcoming = next_step(steps)
        label = roadmaps.labeller([upcoming.skill])(upcoming.skill) if upcoming else None
        active = ActiveHeader(roadmap, label)
    developer = roadmaps.developer
    chip = deadline_chip(developer, roadmap, steps, today)
    has_skills = bool(roadmaps.profile_levels())
    return {"site_header": SiteHeader(developer, active, chip, current, has_skills)}
