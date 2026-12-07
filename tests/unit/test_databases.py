"""Three databases (D34): the developer's `waystack-dev.db`, the agents' `waystack-agent.db`
(a `DATABASE_URL`) and Docker's two volumes. No test touches the developer's file."""

import sqlite3
from pathlib import Path
from sqlite3 import dbapi2

import pytest
import yaml
from sqlalchemy import create_engine

from app.config import PROJECT_ROOT, Settings
from tests.conftest import isolated_settings
from tests.scratch_repo import load_script
from tests.unit.test_migrate_script import run_make

DEV_DATABASE = PROJECT_ROOT / "waystack-dev.db"


def test_the_default_database_is_the_developers_dev_file() -> None:
    assert isolated_settings().database_url == f"sqlite:///{DEV_DATABASE}"


def test_migrate_resolves_the_dev_file_unless_the_environment_says_otherwise(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("DATABASE_URL", raising=False)
    migrate_script = load_script("migrate")
    resolved: list[str] = []
    monkeypatch.setattr(migrate_script, "unknown_revisions", lambda url: resolved.append(url) or [])
    monkeypatch.setattr(migrate_script.command, "upgrade", lambda *_: None)
    monkeypatch.setattr(migrate_script, "Settings", lambda: Settings(_env_file=None))  # pyright: ignore[reportCallIssue]

    migrate_script.main()

    assert resolved == [f"sqlite:///{DEV_DATABASE}"]


@pytest.mark.parametrize("target", ["dev", "setup", "migrate", "seed"])
def test_the_developer_targets_set_no_database_of_their_own(target: str) -> None:
    text = "\n".join(run_make(target))

    assert "DATABASE_URL" not in text
    assert "waystack-agent" not in text
    assert "waystack.db" not in text


def test_the_guard_stops_a_test_that_opens_a_dev_database_file(tmp_path: Path) -> None:
    dev_file = tmp_path / "waystack-dev.db"  # the guard goes by the file name

    with pytest.raises(AssertionError, match=r"waystack-dev\.db"):
        sqlite3.connect(dev_file)
    with pytest.raises(AssertionError, match=r"waystack-dev\.db"):
        sqlite3.connect(str(dev_file))
    with pytest.raises(AssertionError, match=r"waystack-dev\.db"):
        dbapi2.connect(dev_file)  # what SQLAlchemy's pysqlite dialect calls
    assert not dev_file.exists()


def test_the_guard_stops_a_sqlalchemy_engine_on_a_dev_database_file(tmp_path: Path) -> None:
    engine = create_engine(f"sqlite:///{tmp_path / 'waystack-dev.db'}")

    with pytest.raises(AssertionError, match=r"waystack-dev\.db"):
        engine.connect()


def test_the_guard_lets_a_temporary_database_through(tmp_path: Path) -> None:
    sqlite3.connect(tmp_path / "waystack-test.db").close()


def test_the_database_files_are_ignored_by_git() -> None:
    ignored = (PROJECT_ROOT / ".gitignore").read_text().splitlines()

    assert "*.db" in ignored  # covers waystack-dev.db and waystack-agent.db


def test_compose_gives_the_dev_app_and_the_test_app_each_their_own_volume() -> None:
    services = yaml.safe_load((PROJECT_ROOT / "compose.yaml").read_text())["services"]

    assert "profiles" not in services["app"]
    assert services["app"]["volumes"] == ["waystack-dev:/data"]
    assert services["app"]["ports"] == ["127.0.0.1:8000:8000"]
    assert services["app-test"]["profiles"] == ["test"]
    assert services["app-test"]["volumes"] == ["waystack-test:/data"]
    assert services["app-test"]["ports"] == ["127.0.0.1:8001:8000"]


def test_seed_docker_test_resets_the_test_volume_then_restarts_app_test() -> None:
    lines = run_make("seed-docker-test")

    seed = next(i for i, line in enumerate(lines) if "seed_demo.py" in line)
    restart = next(i for i, line in enumerate(lines) if "restart" in line)
    assert seed < restart
    assert all("app-test" in line for line in lines)
    assert all("--profile test" in line for line in lines)
