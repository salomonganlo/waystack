"""The settings of a skill profile that re-plan nothing: domain experience and the preferred
model. (The runway is on `Roadmaps`.)

The application logic that the pages and the JSON API share.
"""

from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm.exc import StaleDataError
from sqlmodel import select

from app.domain.domains import domain_key
from app.llm.factory import ChatModels
from app.models import DomainExperience
from app.roadmaps import Roadmaps

UNKNOWN_MODEL = "That model is not configured: choose one from the list."


def choose_model(roadmaps: Roadmaps, models: ChatModels, name: str | None) -> None:
    """Store the developer's preferred model (None: the default order); one that is not
    configured raises `ValueError` with the message to show."""
    if name is not None and name not in (choice.name for choice in models.choices):
        raise ValueError(UNKNOWN_MODEL)
    developer = roadmaps.developer
    developer.preferred_model = name
    roadmaps.session.add(developer)
    roadmaps.session.commit()


def domain_rows(roadmaps: Roadmaps) -> list[DomainExperience]:
    """The developer's domain experience, by domain."""
    rows = roadmaps.session.exec(
        select(DomainExperience).where(DomainExperience.developer_id == roadmaps.developer.id)
    ).all()
    return sorted(rows, key=lambda row: row.domain_key)


def store_domain(roadmaps: Roadmaps, name: str, years: int) -> bool:
    """Add a checked domain with its years (True), or update the years of the one the
    developer has, in any spelling (False). When another request adds or removes it first,
    the last years win."""
    try:
        return _store_domain(roadmaps, name, years)
    except (IntegrityError, StaleDataError):  # another request came between: look again
        roadmaps.session.rollback()
        return _store_domain(roadmaps, name, years)


def _store_domain(roadmaps: Roadmaps, name: str, years: int) -> bool:
    session, developer_id = roadmaps.session, roadmaps.developer.id
    assert developer_id is not None  # a stored developer
    key = domain_key(name)
    stored = session.exec(
        select(DomainExperience).where(
            DomainExperience.developer_id == developer_id, DomainExperience.domain_key == key
        )
    ).first()
    experience = stored or DomainExperience(
        developer_id=developer_id, domain=name, domain_key=key, years=years
    )
    experience.years = years
    session.add(experience)
    session.commit()
    return stored is None


def find_domain(roadmaps: Roadmaps, row_id: int) -> DomainExperience | None:
    """A row of this developer's domain experience; None for any other id, even one that
    exists."""
    experience = roadmaps.session.get(DomainExperience, row_id)
    if experience is None or experience.developer_id != roadmaps.developer.id:
        return None
    return experience


def rate_domain(roadmaps: Roadmaps, experience: DomainExperience, years: int) -> bool:
    """Change the years of one domain. False, with nothing changed, when a concurrent
    request removed it first."""
    experience.years = years
    roadmaps.session.add(experience)
    try:
        roadmaps.session.commit()
    except StaleDataError:
        roadmaps.session.rollback()
        return False
    return True


def remove_domain_experience(roadmaps: Roadmaps, experience: DomainExperience) -> None:
    """Remove one domain from the profile."""
    roadmaps.session.delete(experience)
    roadmaps.session.commit()
