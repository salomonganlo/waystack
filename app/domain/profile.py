"""Skill profile vocabulary: levels and where a profile skill came from."""

from enum import StrEnum


class Level(StrEnum):
    """How well a developer knows a skill, lowest first."""

    BEGINNER = "Beginner"
    INTERMEDIATE = "Intermediate"
    ADVANCED = "Advanced"
    EXPERT = "Expert"

    @property
    def rank(self) -> int:
        """0 for Beginner up to 3 for Expert, so levels compare by order, not by name."""
        return list(Level).index(self)


class SkillSource(StrEnum):
    MANUAL = "manual"


MAX_YEARS = 50
