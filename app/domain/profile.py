"""Skill profile vocabulary: levels, goal types, learning formats and where a profile skill
came from."""

import math
from enum import StrEnum

MAX_DISPLAY_NAME = 80  # characters; the Developer column and the form validation share it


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


class LearningFormat(StrEnum):
    """How the developer prefers to learn, asked when a roadmap is made."""

    VIDEO = "video"
    READING = "reading"
    HANDS_ON = "hands-on"


class GoalSource(StrEnum):
    """Where a roadmap's target skills came from."""

    TEMPLATE = "template"  # the developer picked a goal template
    AI = "ai"  # the LLM interpreted a free-text goal
    FALLBACK = "fallback"  # the AI failed: the closest goal template by keyword


class SkillSource(StrEnum):
    MANUAL = "manual"
    GITHUB = "github"
    PROGRESS = "progress"  # raised by a done step of a roadmap


MAX_YEARS = 50
MAX_CUSTOM_NAME = 60  # characters in a custom skill's name


def whole_years(value: float) -> int:
    """0 stays 0, anything between 0 and 1 becomes 1, from 1 on partial years are dropped."""
    return math.ceil(value) if 0 < value < 1 else math.floor(value)
