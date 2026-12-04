"""Skill profile vocabulary: levels, goal types and where a profile skill came from."""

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
        return _LEVEL_RANK[self]


_LEVEL_RANK = {level: rank for rank, level in enumerate(Level)}


class GoalType(StrEnum):
    """What a goal aims at: a role, a project or a new stack."""

    ROLE = "role"
    PROJECT = "project"
    NEW_STACK = "new stack"


class SkillSource(StrEnum):
    MANUAL = "manual"
    GITHUB = "github"


MAX_YEARS = 50
