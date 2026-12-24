"""Skill profile vocabulary: levels, goal types, learning formats and where a profile skill
came from."""

import math
from dataclasses import dataclass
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


@dataclass(frozen=True, slots=True)
class RatedSkill:
    """A skill of the profile as a prompt reads it: its name, level and whole years."""

    name: str
    level: Level
    years: int

    def __str__(self) -> str:
        return f"{self.name}: {self.level.value}, {self.years} year{'' if self.years == 1 else 's'}"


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
    """Who first added a profile skill: set at creation and never changed after (#28)."""

    MANUAL = "manual"
    GITHUB = "github"
    CV = "cv"
    GITHUB_CV = "github_cv"  # detected by both import sources
    PROGRESS = "progress"  # raised by a done step of a roadmap


MAX_YEARS = 50
YEARS_ERROR = f"Years of experience must be a whole number from 0 to {MAX_YEARS}."
MAX_CUSTOM_NAME = 60  # characters in a custom skill's name
MAX_GOAL_TEXT = 300  # characters of a free-text goal, and of a project description


def whole_years(value: float) -> int:
    """0 stays 0, anything between 0 and 1 becomes 1, from 1 on partial years are dropped."""
    return math.ceil(value) if 0 < value < 1 else math.floor(value)


def years_input(raw: str) -> int | str:
    """Posted years as a whole number when they are plain ASCII digits, else the text itself
    (for validation to refuse): "1.5", "1e1", "+3", " 3" and non-ASCII digits stay text."""
    return int(raw) if len(raw) <= 3 and raw.isascii() and raw.isdecimal() else raw


def parse_years(raw: str) -> int:
    """Whole years from 0 to `MAX_YEARS`; anything else raises `ValueError`."""
    years = years_input(raw)
    if isinstance(years, int) and years <= MAX_YEARS:
        return years
    raise ValueError(raw)
