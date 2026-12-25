"""The developer's own changes to a roadmap's gap: which skill is meant, and what may change.

The application logic that the pages and the JSON API share. `Roadmaps` stores an addition
and undoes an adjustment, both within the path's step limit.
"""

from app.api.profile import custom_skill_named
from app.domain import gap
from app.models import GapAdjustment, Roadmap
from app.roadmaps import Roadmaps
from app.skill_profile import ProfileError

MANDATORY_ERROR = "AI-assisted coding is always part of the path: it cannot be excluded."
NOT_IN_GAP = "That skill is not in this gap."


def skill_named(roadmaps: Roadmaps, name: str) -> gap.SkillKey:
    """A name from the skill graph means that skill; any other is a custom skill, stored if
    new. A name that cannot be one raises `ProfileError`."""
    if graph_skill := roadmaps.graph.find_by_name(name):
        return graph_skill.id
    if not name.strip():
        raise ProfileError("Enter the name of the skill to add.")
    custom_skill = custom_skill_named(roadmaps.session, roadmaps.graph, name)
    assert custom_skill.id is not None  # stored by custom_skill_named
    return gap.CustomSkillRef(custom_skill.id)


def exclude_from_gap(
    roadmaps: Roadmaps, roadmap: Roadmap, skill: gap.SkillKey | None
) -> str | None:
    """Store the exclusion of a gap item, or say why not: a mandatory skill stays, and only
    a skill of the gap can be excluded."""
    assert roadmap.id is not None  # a stored roadmap
    current = roadmaps.gap(roadmap)
    if any(item.mandatory and item.skill == skill for item in (*current.items, *current.covered)):
        return MANDATORY_ERROR
    if skill is None or skill not in {item.skill for item in current.items}:
        return NOT_IN_GAP
    roadmaps.session.add(GapAdjustment.storing(roadmap.id, gap.GapAdjustment.exclude(skill)))
    roadmaps.session.commit()
    return None


def find_adjustment(
    roadmaps: Roadmaps, roadmap: Roadmap, adjustment_id: int
) -> GapAdjustment | None:
    """An adjustment of this roadmap; None for any other id, even one that exists."""
    adjustment = roadmaps.session.get(GapAdjustment, adjustment_id)
    if adjustment is None or adjustment.roadmap_id != roadmap.id:
        return None
    return adjustment
