"""The demo seed command: three invented developers, idempotent, local database only."""

import socket
import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from pydantic import SecretStr
from sqlalchemy import Engine
from sqlalchemy.exc import OperationalError
from sqlmodel import Session, col, create_engine, select

from app import seed
from app.config import PROJECT_ROOT
from app.domain.evidence import Verdict
from app.domain.gap import AdjustmentKind
from app.domain.path import StepStatus
from app.domain.skill_graph import load_skill_graph
from app.models import (
    CustomSkill,
    Developer,
    EvidenceSubmission,
    GapAdjustment,
    PathVersion,
    ProfileSkill,
    Roadmap,
)
from app.roadmaps import Roadmaps
from tests.conftest import isolated_settings
from tests.databases import stored_rows

PYTHON_DEV = "python.dev@example.com"
FRONTEND_DEV = "frontend.dev@example.com"
NEWCOMER = "new.dev@example.com"
RUST_NAME = "Rust"


@pytest.fixture
def connect_attempts(monkeypatch: pytest.MonkeyPatch) -> list[object]:
    """Every socket connection tried, which fail. The AI paths swallow the error into their
    fallback, so a test must look at this list: a raise alone would go unseen."""
    attempts: list[object] = []

    def no_network(self: socket.socket, address: object) -> None:
        attempts.append(address)
        raise OSError("seeding must not use the network")

    monkeypatch.setattr(socket.socket, "connect", no_network)
    return attempts


@pytest.fixture
def seeded_url(
    empty_database_url: str, monkeypatch: pytest.MonkeyPatch, connect_attempts: list[object]
) -> str:
    """A temporary database that stands in for the developer's own."""
    monkeypatch.setattr(seed, "is_developers_own", empty_database_url.__eq__)
    return empty_database_url


@pytest.fixture
def engine(seeded_url: str) -> Iterator[Engine]:
    # A key in the environment must not make the seed call the LLM.
    settings = isolated_settings(database_url=seeded_url, anthropic_api_key=SecretStr("test-key"))
    seed.seed_demo(settings)
    engine = create_engine(seeded_url)
    yield engine
    engine.dispose()


def dump(url: str) -> dict[str, list[tuple[Any, ...]]]:
    """Every row of every table, without the clock-made created_at columns."""
    return stored_rows(create_engine(url), without="created_at")


def developer(session: Session, email: str) -> Developer:
    return session.exec(select(Developer).where(Developer.email == email)).one()


def test_seeding_twice_gives_the_same_state(seeded_url: str, engine: Engine) -> None:
    first = dump(seeded_url)

    seed.seed_demo(isolated_settings(database_url=seeded_url))

    assert dump(seeded_url) == first


def test_seeding_makes_no_network_connection(
    engine: Engine, connect_attempts: list[object]
) -> None:
    assert connect_attempts == []


def test_the_documented_command_runs_and_refuses_without_confirmation() -> None:
    """README step 4, as typed from the project folder: no import error, exit code 2."""
    root = Path(seed.__file__).resolve().parent.parent

    result = subprocess.run(
        [sys.executable, "scripts/seed_demo.py"], cwd=root, capture_output=True, text=True
    )

    assert result.returncode == 2, result.stderr
    assert "--yes" in result.stderr
    assert "ModuleNotFoundError" not in result.stderr


def test_every_email_is_an_example_address_and_there_are_three_developers(engine: Engine) -> None:
    with Session(engine) as session:
        emails = {d.email for d in session.exec(select(Developer)).all()}

    assert emails == {PYTHON_DEV, FRONTEND_DEV, NEWCOMER}
    assert all(email and email.endswith("@example.com") for email in emails)


def test_years_are_whole_numbers(engine: Engine) -> None:
    with Session(engine) as session:
        years = [row.years for row in session.exec(select(ProfileSkill)).all()]

    assert years
    assert all(float(y).is_integer() for y in years)


def test_the_python_developer_is_two_steps_into_python_backend(engine: Engine) -> None:
    with Session(engine) as session:
        dev = developer(session, PYTHON_DEV)
        (roadmap,) = session.exec(select(Roadmap).where(Roadmap.developer_id == dev.id)).all()
        graph = load_skill_graph(PROJECT_ROOT / "skills.json")
        version = Roadmaps(session, graph, dev).latest_version(roadmap)
        assert version is not None
        statuses = [s.status for s in version.steps]
        evidence = session.exec(select(EvidenceSubmission)).all()

        assert roadmap.template_id == "python-backend"
        assert roadmap.is_active
        assert statuses.count(StepStatus.DONE) == 1
        assert statuses.count(StepStatus.DONE_SELF_REPORTED) == 1
        assert statuses.count(StepStatus.PENDING) == len(statuses) - 2
        (reviewed,) = [s for s in version.steps if s.status is StepStatus.DONE]
        assert [(e.skill, e.verdict) for e in evidence] == [(reviewed.skill, Verdict.DONE)]


def test_the_frontend_developer_has_a_fresh_ai_roadmap_and_an_older_react_one(
    engine: Engine,
) -> None:
    with Session(engine) as session:
        dev = developer(session, FRONTEND_DEV)
        roadmaps = session.exec(
            select(Roadmap).where(Roadmap.developer_id == dev.id).order_by(col(Roadmap.id))
        ).all()
        by_template = {r.template_id: r for r in roadmaps}
        ai, react = by_template["ai-engineer"], by_template["react-frontend"]
        react_adjustments = session.exec(
            select(GapAdjustment).where(GapAdjustment.roadmap_id == react.id)
        ).all()
        (ai_version,) = session.exec(
            select(PathVersion).where(PathVersion.roadmap_id == ai.id)
        ).all()
        rust = session.exec(select(CustomSkill).where(CustomSkill.name == RUST_NAME)).one()

        assert len(roadmaps) == 2
        assert ai.is_active and not react.is_active
        assert ai_version.number == 1  # freshly created: no step done yet
        assert {s.status for s in ai_version.steps} == {StepStatus.PENDING}
        assert {(a.kind, a.skill_id, a.custom_skill_id) for a in react_adjustments} >= {
            (AdjustmentKind.ADD, None, rust.id)
        }
        excluded = [a for a in react_adjustments if a.kind is AdjustmentKind.EXCLUDE]
        assert len(excluded) == 1
        assert excluded[0].skill_id is not None

        # Each change of the gap made its own version, so the history tells them apart.
        react_versions = session.exec(
            select(PathVersion).where(PathVersion.roadmap_id == react.id)
        ).all()
        docker = excluded[0].skill_id
        with_docker = [any(s.skill_id == docker for s in v.steps) for v in react_versions]
        with_rust = [any(s.custom_skill_id == rust.id for s in v.steps) for v in react_versions]
        assert [v.number for v in react_versions] == [1, 2, 3, 4]
        assert with_docker == [False, True, False, False]
        assert with_rust == [False, False, False, True]


def test_the_newcomer_has_no_skills_and_no_roadmap(engine: Engine) -> None:
    with Session(engine) as session:
        dev = developer(session, NEWCOMER)
        skills = session.exec(select(ProfileSkill).where(ProfileSkill.developer_id == dev.id))
        roadmaps = session.exec(select(Roadmap).where(Roadmap.developer_id == dev.id))

        assert skills.all() == []
        assert roadmaps.all() == []


def test_it_refuses_without_confirmation(
    seeded_url: str, capsys: pytest.CaptureFixture[str]
) -> None:
    code = seed.main([], isolated_settings(database_url=seeded_url))

    assert code != 0
    assert "--yes" in capsys.readouterr().err
    assert dump(seeded_url) == {}


def test_it_refuses_a_database_that_is_not_the_local_default(
    seeded_url: str, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    elsewhere = tmp_path / "elsewhere.db"
    elsewhere.write_text("not to be touched")

    code = seed.main(["--yes"], isolated_settings(database_url=f"sqlite:///{elsewhere}"))

    assert code != 0
    assert "local" in capsys.readouterr().err
    assert elsewhere.read_text() == "not to be touched"
    assert dump(seeded_url) == {}


def test_the_container_flag_seeds_the_configured_database_wherever_it_is(
    tmp_path: Path,
) -> None:
    elsewhere = f"sqlite:///{tmp_path / 'volume.db'}"

    code = seed.main(["--yes", "--configured-database"], isolated_settings(database_url=elsewhere))

    assert code == 0
    assert len(dump(elsewhere)["developer"]) == 3


def test_a_confirmed_run_on_the_local_database_seeds_it(seeded_url: str) -> None:
    code = seed.main(["--yes"], isolated_settings(database_url=seeded_url))

    assert code == 0
    assert len(dump(seeded_url)["developer"]) == 3


@pytest.mark.parametrize(
    "url",
    [
        isolated_settings().database_url,
        "sqlite:///waystack-dev.db",  # from the project folder, as `make` runs
        f"sqlite:///{PROJECT_ROOT / 'waystack-dev.db'}",
    ],
)
def test_the_plain_command_resets_the_developers_own_database(url: str) -> None:
    assert seed.is_developers_own(url)


LOCAL = "postgresql+psycopg://127.0.0.1:1"  # nothing listens there


@pytest.mark.parametrize(
    ("url", "why"),
    [
        (f"{LOCAL}/waystack", "waystack"),
        (f"{LOCAL}/postgres", "postgres"),
        (f"{LOCAL}/waystack_dev?dbname=waystack", "query"),
        (f"{LOCAL}/waystack_dev?host=db.example.com", "query"),
        ("postgresql+psycopg://db.example.com/waystack_dev", "this machine"),
        ("postgresql+psycopg:///waystack_dev", "this machine"),
    ],
)
def test_it_never_resets_a_postgres_database_that_is_not_a_local_one(url: str, why: str) -> None:
    with pytest.raises(ValueError, match=why):
        seed.main(["--yes", "--configured-database"], isolated_settings(database_url=url))


def test_the_plain_command_resets_the_developers_postgres_database_too(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """`make seed` and `make dev` with a `DATABASE_URL` on `waystack_dev`."""
    seeded: list[str] = []
    monkeypatch.setattr(seed, "seed_demo", lambda settings: seeded.append(settings.database_url))

    assert seed.main(["--yes"], isolated_settings(database_url=f"{LOCAL}/waystack_dev")) == 0

    assert seeded == [f"{LOCAL}/waystack_dev"]


@pytest.mark.parametrize("name", ["waystack_agent", "waystack_dev?dbname=waystack"])
def test_the_plain_command_resets_no_other_postgres_database(
    name: str, capsys: pytest.CaptureFixture[str]
) -> None:
    assert seed.main(["--yes"], isolated_settings(database_url=f"{LOCAL}/{name}")) == 2
    assert "Refusing" in capsys.readouterr().err


def test_a_postgres_that_cannot_be_reset_says_what_to_do_in_one_line(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def unreachable(_settings: object) -> None:
        raise OperationalError("SELECT 1", {}, Exception("connection refused"))

    monkeypatch.setattr(seed, "seed_demo", unreachable)

    assert seed.main(["--yes"], isolated_settings(database_url=f"{LOCAL}/waystack_dev")) == 1

    (message,) = capsys.readouterr().err.splitlines()
    assert "make db" in message


def test_make_dev_seeds_a_new_sqlite_file_and_never_resets_it_afterwards(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    file = tmp_path / "earlier.db"  # stands in for waystack-dev.db, which no test may open
    monkeypatch.setattr(seed, "SQLITE_FILE", file)
    settings = isolated_settings(database_url=f"sqlite:///{file}")
    as_make_dev = ["--yes", "--keep-sqlite-file"]
    assert seed.main(as_make_dev, settings) == 0
    engine = create_engine(settings.database_url)
    with Session(engine) as session:
        session.add(Developer(display_name="Kept", email="kept@example.com"))
        session.commit()
    engine.dispose()

    assert seed.main(as_make_dev, settings) == 0

    assert "make seed" in capsys.readouterr().out
    with Session(engine) as session:
        assert developer(session, "kept@example.com")
    engine.dispose()

    assert seed.main(["--yes"], settings) == 0  # `make seed`, asked for by name
    with Session(engine) as session:
        assert len(session.exec(select(Developer)).all()) == 3
    engine.dispose()


def test_seeding_does_not_repeat_the_notice_about_an_earlier_file(
    seeded_url: str, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    earlier = Path(seed.__file__)  # any file that exists
    monkeypatch.setattr("app.db.SQLITE_FILE", earlier)
    settings = isolated_settings()
    settings.database_url = seeded_url
    settings.model_fields_set.discard("database_url")

    seed.seed_demo(settings)

    assert "earlier data" not in caplog.text
