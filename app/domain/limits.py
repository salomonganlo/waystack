"""The limits on what one roadmap can make the app pay for: each step may cost a chat model
call and a search, at each enrichment attempt. Pure: no I/O."""

from dataclasses import dataclass
from datetime import timedelta

DEFAULT_MAX_PATH_STEPS = 40  # any goal fits: 15 AI-chosen targets, their parents, the baseline
DEFAULT_MAX_ENRICHMENT_ATTEMPTS = 5


@dataclass(frozen=True, slots=True)
class Limits:
    """`path_steps`: the most steps a developer's own gap changes may grow a path to, and
    the most steps one enrichment attempt pays for. `enrichment_attempts`: per path version.
    `enrichment_lease`: how long a claim blocks other attempts when its request never ends."""

    path_steps: int = DEFAULT_MAX_PATH_STEPS
    enrichment_attempts: int = DEFAULT_MAX_ENRICHMENT_ATTEMPTS
    enrichment_lease: timedelta = timedelta(minutes=1)


def too_many_steps(limit: int) -> str:
    """Why a gap change is refused, as the developer reads it."""
    return (
        f"This would take the path past its limit of {limit} steps."
        " Exclude a skill or undo an addition first."
    )
