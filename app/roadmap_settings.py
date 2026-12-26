"""What a developer sets on one roadmap: its target domain, the buffer before the runway's
end, the fewest job posts the market needs, and a building roadmap's project description.

The application logic that the pages and the JSON API share. A refused text raises
`ValueError` with the message to show; each caller checks the numbers as it reads them.
"""

from app.domain.domains import optional_domain
from app.domain.profile import MAX_GOAL_TEXT
from app.models import Roadmap
from app.roadmaps import Roadmaps

DESCRIPTION_ERROR = f"Describe your project in 1 to {MAX_GOAL_TEXT} characters."


def set_target_domain(roadmaps: Roadmaps, roadmap: Roadmap, domain: str) -> None:
    """Set, change or clear (blank) the roadmap's one target domain. It changes no step
    estimate, so nothing re-plans; the market snapshot, if any, is then out of date."""
    roadmap.target_domain = optional_domain(domain)
    _store(roadmaps, roadmap)


def set_buffer(roadmaps: Roadmaps, roadmap: Roadmap, weeks: int) -> None:
    """Set the roadmap's own job-search or launch buffer (0 to `MAX_BUFFER_WEEKS`)."""
    roadmap.buffer_weeks = weeks
    _store(roadmaps, roadmap)


def set_market_minimum(roadmaps: Roadmaps, roadmap: Roadmap, posts: int) -> None:
    """Set the fewest job posts the market needs to order this roadmap (from
    `MIN_MINIMUM_SAMPLE` to `MAX_MINIMUM_SAMPLE`)."""
    roadmap.market_min_posts = posts
    _store(roadmaps, roadmap)


def set_project_description(roadmaps: Roadmaps, roadmap: Roadmap, description: str) -> None:
    """Change what a building roadmap's project is. Its product needs no longer match it."""
    text = " ".join(description.split())
    if not text or len(text) > MAX_GOAL_TEXT or "\x00" in text:  # Postgres stores no NUL
        raise ValueError(DESCRIPTION_ERROR)
    roadmap.project_description = None if text == roadmap.goal_text else text
    _store(roadmaps, roadmap)


def _store(roadmaps: Roadmaps, roadmap: Roadmap) -> None:
    roadmaps.session.add(roadmap)
    roadmaps.session.commit()
