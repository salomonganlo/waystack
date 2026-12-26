"""Whose database is whose (D34, D49): the developer's `waystack_dev` on the local Postgres (or
`waystack-dev.db`), the agents' own through `DATABASE_URL`, and Docker's two volumes. No test
touches the developer's."""

import re
import sqlite3
import subprocess
from pathlib import Path
from sqlite3 import dbapi2
from typing import Any

import pytest
import yaml
from fastapi.testclient import TestClient
from sqlalchemy import Engine, create_engine
from sqlalchemy.exc import OperationalError

from app import db, main
from app.config import PROJECT_ROOT, Settings
from tests.conftest import isolated_settings
from tests.makefile import commands_of
from tests.scratch_repo import load_script


def test_the_default_database_is_the_developers_on_the_local_postgres() -> None:
    password = re.search(r"ROLE waystack_developer LOGIN PASSWORD '(.+)'", created_at_first_start())

    assert password is not None
    assert isolated_settings().database_url == (
        f"postgresql+psycopg://waystack_developer:{password[1]}@127.0.0.1:54329/waystack_dev"
    )


def test_migrate_resolves_the_default_unless_the_environment_says_otherwise(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("DATABASE_URL", raising=False)
    migrate_script = load_script("migrate")
    resolved: list[str] = []
    monkeypatch.setattr(migrate_script, "unknown_revisions", lambda url: resolved.append(url) or [])
    monkeypatch.setattr(migrate_script.command, "upgrade", lambda *_: None)
    monkeypatch.setattr(migrate_script, "Settings", lambda: Settings(_env_file=None))  # pyright: ignore[reportCallIssue]

    migrate_script.main()

    assert resolved == [isolated_settings().database_url]


@pytest.mark.parametrize("target", ["dev", "setup", "migrate", "seed"])
def test_the_developer_targets_set_no_database_of_their_own(target: str) -> None:
    text = "\n".join(commands_of(target))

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

    assert "deletions-*.jsonl" in ignored  # saved deletion records (#255)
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
    lines = commands_of("seed-docker-test")

    seed = next(i for i, line in enumerate(lines) if "seed_demo.py" in line)
    restart = next(i for i, line in enumerate(lines) if "restart" in line)
    assert seed < restart
    assert all("app-test" in line for line in lines)
    assert all("--profile test" in line for line in lines)


def postgres_compose() -> dict[str, Any]:
    return yaml.safe_load((PROJECT_ROOT / "compose.postgres.yaml").read_text())


def test_postgres_runs_on_this_machine_only_with_its_data_on_a_volume() -> None:
    compose = postgres_compose()
    db = compose["services"]["db"]

    assert db["image"] == "postgres:18-alpine"
    assert db["ports"] == ["127.0.0.1:54329:5432"]
    # Version 18 keeps its data in a subfolder of this one; a mount on `…/data` keeps nothing.
    assert db["volumes"] == ["waystack-postgres:/var/lib/postgresql"]
    assert "waystack-postgres" in compose["volumes"]


def created_at_first_start() -> str:
    return postgres_compose()["configs"]["databases"]["content"]


def test_the_agent_role_owns_every_local_database_but_the_developers() -> None:
    owners = dict(
        re.findall(r"^CREATE DATABASE (\w+) OWNER (\w+);$", created_at_first_start(), re.MULTILINE)
    )

    assert owners == {
        "waystack_dev": "waystack_developer",
        "waystack_agent": "waystack_agent",
        "waystack_scratch": "waystack_agent",
        "waystack_test": "waystack_agent",
    }


def test_only_the_developers_role_can_connect_to_their_database() -> None:
    sql = created_at_first_start()
    roles = dict(re.findall(r"^CREATE ROLE (\w+) (.+) PASSWORD '[^']+';$", sql, re.MULTILINE))

    assert "REVOKE ALL ON DATABASE waystack_dev FROM PUBLIC;" in sql
    assert "GRANT" not in sql
    assert "ALTER ROLE postgres PASSWORD NULL;" in sql  # no superuser over the open port
    # Neither is a superuser. The tests create databases; that alone copies or renames no
    # database of another owner.
    assert roles == {"waystack_developer": "LOGIN", "waystack_agent": "LOGIN CREATEDB"}


def test_starting_postgres_starts_no_app_and_no_app_container_uses_it() -> None:
    """The hook that keeps agents off `waystack_dev` cannot see what a container opens."""
    apps = yaml.safe_load((PROJECT_ROOT / "compose.yaml").read_text())["services"]

    assert list(postgres_compose()["services"]) == ["db"]
    assert postgres_compose()["name"] == "waystack-postgres"  # the same in every worktree
    for app in apps.values():
        assert app["environment"]["DATABASE_URL"].startswith("sqlite:")


def test_one_command_starts_postgres_and_one_runs_the_tests_on_it() -> None:
    assert commands_of("db") == ["docker compose -f compose.postgres.yaml up --detach --wait"]
    (tests,) = commands_of("test-postgres")
    # The address in the one form the database hook accepts.
    address = r"postgresql\+psycopg://waystack_agent:[\w.~!*+=:-]+@127\.0\.0\.1:54329/waystack_test"
    assert re.fullmatch(rf"TEST_DATABASE_URL={address} uv run pytest -n 4", tests)


def test_ci_runs_the_suite_on_the_local_postgres_with_its_roles() -> None:
    workflow = yaml.safe_load((PROJECT_ROOT / ".github" / "workflows" / "ci.yml").read_text())
    runs = [step.get("run") for step in workflow["jobs"]["postgres"]["steps"]]

    assert runs.index("make db") < runs.index("make test-postgres")


def test_the_database_address_is_not_in_the_repr_of_the_settings() -> None:
    settings = isolated_settings(database_url="postgresql+psycopg://offline.invalid/waystack_dev")

    assert "offline.invalid" not in repr(settings)


SQLITE = "sqlite:///waystack-dev.db"
LOCAL_SERVER = "postgresql+psycopg://waystack_agent@127.0.0.1:54329/waystack_agent"


def start_database(url: str, monkeypatch: pytest.MonkeyPatch, *, docker: int | None) -> list[str]:
    """Run scripts/start_database.py with a made-up `docker` that exits with this code (None:
    not installed); returns its exit code, then the commands it ran."""
    script = load_script("start_database")
    ran: list[str] = []

    def run(command: list[str], **_: object) -> subprocess.CompletedProcess[str]:
        ran.append(" ".join(command))
        return subprocess.CompletedProcess(command, docker or 0)

    monkeypatch.setattr(script.shutil, "which", lambda _name: None if docker is None else "docker")
    monkeypatch.setattr(script.subprocess, "run", run)
    monkeypatch.setattr(script, "Settings", lambda: isolated_settings(database_url=url))
    return [str(script.main()), *ran]


@pytest.mark.parametrize("url", [isolated_settings().database_url, LOCAL_SERVER])
def test_the_first_start_starts_the_local_postgres(
    url: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert start_database(url, monkeypatch, docker=0) == ["0", "make db"]


@pytest.mark.parametrize(
    "url",
    [
        SQLITE,
        "postgresql+psycopg://db.example.com/waystack",
        "postgresql+psycopg://127.0.0.1:5432/waystack_dev",
    ],
)
def test_no_server_is_started_for_another_database(
    url: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert start_database(url, monkeypatch, docker=None) == ["0"]


@pytest.mark.parametrize("docker", [None, 1])
def test_without_docker_the_first_start_says_how_to_go_on(
    docker: int | None, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    code, *_ = start_database(isolated_settings().database_url, monkeypatch, docker=docker)

    assert code == "1"
    message = capsys.readouterr().err
    assert "Docker" in message
    assert f"DATABASE_URL={SQLITE}" in message


def test_the_app_says_what_to_do_when_its_postgres_does_not_answer(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def refused(_engine: Engine) -> None:
        raise OperationalError("SELECT 1", {}, Exception("connection refused"))

    monkeypatch.setattr(db, "migrate_to_head", refused)

    with pytest.raises(db.DatabaseUnavailable) as raised:
        db.create_db_engine("postgresql+psycopg://user:test-key@127.0.0.1:1/waystack_test", 1)

    assert "make db" in str(raised.value)
    assert f"DATABASE_URL={SQLITE}" in str(raised.value)
    assert "test-key" not in str(raised.value)


@pytest.mark.parametrize(
    ("earlier_file", "configured", "told"),
    [(True, None, True), (False, None, False), (True, SQLITE, False)],
)
def test_someone_with_an_earlier_sqlite_file_is_told_how_to_keep_using_it(
    earlier_file: bool,
    configured: str | None,
    told: bool,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    file = tmp_path / "waystack-dev.db"
    if earlier_file:
        file.write_bytes(b"kept as it is")
    monkeypatch.setattr(db, "SQLITE_FILE", file)
    settings = isolated_settings(**({"database_url": configured} if configured else {}))

    notice = db.earlier_file_notice(settings)

    assert (notice is not None) is told
    if notice:
        assert f"DATABASE_URL={SQLITE}" in notice
        assert "`make dev` keeps its data" in notice
        assert file.read_bytes() == b"kept as it is"


def test_the_app_says_once_at_startup_that_an_earlier_file_is_there(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, empty_database_url: str
) -> None:
    monkeypatch.setattr(main, "earlier_file_notice", lambda _: "Your earlier data is still in x.")

    with TestClient(main.create_app(isolated_settings(database_url=empty_database_url))) as client:
        client.get("/")

    assert caplog.messages.count("Your earlier data is still in x.") == 1
