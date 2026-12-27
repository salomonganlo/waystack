"""The download holds everything of the developer (#262): a table or a text that nobody thought
of fails here. That it holds nothing of anyone else is in tests/acceptance/test_isolation.py."""

from collections.abc import Iterator
from datetime import UTC, datetime

import pytest
from sqlalchemy import Engine
from sqlmodel import Session, SQLModel

from app.config import PROJECT_ROOT
from app.data_export import export_data
from app.db import create_db_engine
from app.domain.profile import Level
from app.domain.skill_graph import load_skill_graph
from app.models import Developer, ProfileSkill

EXPORTED = {
    "developer",
    "account",
    "assistant_approval",
    "web_session",  # when, never the hash
    "custom_skills",
    "profileskill",
    "domain_experience",
    "roadmap",
    "roadmaptarget",
    "roadmap_follow_up",
    "gapadjustment",
    "product_needs",
    "target_company",
    "market_snapshot",
    "path_version",
    "step",
    "path_change",
    "evidence_submission",
    "paid_call",
}
LEFT_OUT = {
    "running_check": "says for minutes which request is at work; its question is only a digest",
    "account_deletion": "only of people who are deleted: nobody who can download has one",
    "budget_warning": "about the whole site's budget: nothing of any developer",
}


def test_every_table_is_exported_or_left_out_for_a_reason() -> None:
    assert SQLModel.metadata.tables.keys() == EXPORTED | LEFT_OUT.keys()
    assert not EXPORTED & LEFT_OUT.keys()


@pytest.fixture
def engine(database_url: str) -> Iterator[Engine]:
    engine = create_db_engine(database_url, busy_timeout_seconds=10)
    yield engine
    engine.dispose()


def test_a_skill_that_the_graph_lacks_is_exported_by_its_id(engine: Engine) -> None:
    with Session(engine) as session:
        developer = Developer(display_name="Ada Example")
        session.add(developer)
        session.flush()
        assert developer.id is not None
        session.add(
            ProfileSkill(developer_id=developer.id, skill_id=99999, level=Level.EXPERT, years=3)
        )
        session.commit()
        graph = load_skill_graph(PROJECT_ROOT / "skills.json")

        export = export_data(session, graph, developer, now=datetime.now(UTC))

    (skill,) = export.skill_profile
    assert (skill.skill.skill_id, skill.skill.name, skill.years) == (99999, "", 3)
