"""The skill map of the signed-in developer: the application logic that the page and the JSON
API share."""

from app.domain.skill_map import SkillMap, skill_map
from app.models import Roadmap
from app.roadmaps import Roadmaps


def current_skill_map(roadmaps: Roadmaps) -> tuple[Roadmap | None, SkillMap]:
    """The active roadmap, if any, and where the developer stands on each skill: against their
    skill profile and that roadmap's latest path version, re-planned first when the
    profile or the gap changed, as for the header."""
    roadmaps.replan_active()
    active = roadmaps.active()
    latest = roadmaps.latest_version(active) if active else None
    steps = latest.steps if latest else []
    return active, skill_map(roadmaps.graph, roadmaps.profile_levels(), steps)
