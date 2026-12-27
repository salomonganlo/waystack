"""What the header of every signed-in page shows (#186, #225): the active roadmap, the deadline
chip and whether there is a skill map. Built on each render from stored data, never
stored itself."""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date

from app.models import Developer, Roadmap, Step
from app.roadmap_page import path_forecast, roadmap_deadline
from app.roadmaps import Roadmaps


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
    active: Roadmap | None  # linked as "My roadmap", named by its goal
    chip: DeadlineChip | None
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


def build_header(roadmaps: Roadmaps, today: date) -> SiteHeader:
    """The header, with the active roadmap's deadline as last planned."""
    roadmap = roadmaps.active()
    latest = roadmaps.latest_version(roadmap) if roadmap else None
    steps = latest.steps if latest else []
    developer = roadmaps.developer
    chip = deadline_chip(developer, roadmap, steps, today)
    has_skills = bool(roadmaps.profile_levels())
    return SiteHeader(developer, roadmap, chip, has_skills)
