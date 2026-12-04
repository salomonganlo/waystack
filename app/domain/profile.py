"""Skill profile vocabulary: levels and where a profile skill came from."""

from enum import StrEnum


class Level(StrEnum):
    """How well a developer knows a skill, lowest first."""

    BEGINNER = "Beginner"
    INTERMEDIATE = "Intermediate"
    ADVANCED = "Advanced"
    EXPERT = "Expert"


class SkillSource(StrEnum):
    MANUAL = "manual"
    GITHUB = "github"


MAX_YEARS = 50
