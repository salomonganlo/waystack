"""`make migrate`: upgrade the local database; a foreign revision stops with a one-line fix."""

import subprocess

import pytest
from alembic import command
from alembic.config import Config
from alembic.script import ScriptDirectory
from sqlalchemy import text
from sqlalchemy.exc import OperationalError
from sqlmodel import create_engine

from app.config import PROJECT_ROOT
from app.db import ALEMBIC_INI
from tests.conftest import isolated_settings
from tests.scratch_repo import load_script

migrate_script = load_script("migrate")


@pytest.fixture
def database(empty_database_url: str, monkeypatch: pytest.MonkeyPatch) -> str:
    monkeypatch.setenv("DATABASE_URL", empty_database_url)
    return empty_database_url


def stamped_revision(url: str) -> str | None:
    with create_engine(url).connect() as connection:
        return connection.execute(text("SELECT version_num FROM alembic_version")).scalar()


def test_a_new_database_is_migrated_to_head(database: str) -> None:
    assert migrate_script.main() == 0
    assert stamped_revision(database) == migrate_script.head_revision()


def test_a_database_that_is_behind_is_upgraded_to_head(database: str) -> None:
    config = Config(ALEMBIC_INI)
    previous = ScriptDirectory.from_config(config).get_revision("head").down_revision
    assert isinstance(previous, str)
    command.upgrade(config, previous)
    assert stamped_revision(database) == previous

    assert migrate_script.main() == 0

    assert stamped_revision(database) == migrate_script.head_revision()


def test_migrating_twice_succeeds(database: str) -> None:
    assert migrate_script.main() == 0
    assert migrate_script.main() == 0


def test_a_database_stamped_with_an_unknown_revision_stops_with_one_line_naming_the_reset(
    database: str, capsys: pytest.CaptureFixture[str]
) -> None:
    assert migrate_script.main() == 0
    with create_engine(database).begin() as connection:
        connection.execute(text("UPDATE alembic_version SET version_num = 'from_another_branch'"))
    capsys.readouterr()

    assert migrate_script.main() == 1

    # pytest's log capture echoes alembic's INFO lines on stderr; the message is one line.
    messages = [line for line in capsys.readouterr().err.splitlines() if "INFO" not in line]
    assert len(messages) == 1
    assert "seed_demo.py --yes --configured-database" in messages[0]
    assert "from_another_branch" in messages[0]
    assert stamped_revision(database) == "from_another_branch"


@pytest.mark.parametrize(
    ("url", "command"),
    [
        ("sqlite:////tmp/waystack-agent.db", "--configured-database"),
        ("postgresql+psycopg://127.0.0.1:1/waystack_agent", "--configured-database"),
        ("postgresql+psycopg://127.0.0.1:1/waystack_dev", "make seed"),
        (isolated_settings().database_url, "make seed"),
    ],
)
def test_the_hint_names_the_command_that_can_reset_this_database(url: str, command: str) -> None:
    assert command in migrate_script.reset_command(url)


def test_no_command_is_suggested_for_a_database_that_is_never_reset() -> None:
    hosted = "postgresql+psycopg://db.example.com/waystack"

    assert migrate_script.reset_command(hosted) is None


def test_a_postgres_that_does_not_answer_is_one_line_naming_make_db(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def refused(_url: str) -> list[str]:
        raise OperationalError("SELECT 1", {}, Exception("connection refused"))

    monkeypatch.setattr(migrate_script, "unknown_revisions", refused)
    monkeypatch.setattr(migrate_script, "Settings", isolated_settings)

    assert migrate_script.main() == 1

    (message,) = capsys.readouterr().err.splitlines()
    assert "make db" in message


def run_make(*targets: str) -> list[str]:
    result = subprocess.run(
        ["make", "-n", *targets], cwd=PROJECT_ROOT, capture_output=True, text=True, check=True
    )
    return [line for line in result.stdout.splitlines() if line.strip()]


def order_of(lines: list[str], steps: list[str]) -> list[int]:
    return [next(i for i, line in enumerate(lines) if step in line) for step in steps]


def test_setup_runs_the_steps_in_order() -> None:
    positions = order_of(
        run_make("setup"),
        [
            "uv sync",
            "git config core.hooksPath .githooks",
            "scripts/check_env.py",
            "scripts/build_css.py",
            "scripts/start_database.py",
            "scripts/migrate.py",
        ],
    )

    assert positions == sorted(positions)


def test_setup_sets_the_three_git_settings_locally_only() -> None:
    git_lines = [line for line in run_make("setup") if "git config" in line]

    assert sorted(git_lines) == [
        "git config core.hooksPath .githooks",
        "git config pull.ff only",
        "git config pull.rebase false",
    ]


def test_dev_prepares_then_seeds_then_serves_without_migrating() -> None:
    lines = run_make("dev")

    positions = order_of(
        lines,
        [
            "uv sync",
            "scripts/build_css.py",
            "scripts/start_database.py",
            "scripts/seed_demo.py",
            "fastapi dev",
        ],
    )
    assert positions == sorted(positions)
    assert not any("scripts/migrate.py" in line for line in lines)


def test_setup_is_the_dev_preparation_then_migrate() -> None:
    prepare, setup = run_make("prepare"), run_make("setup")

    assert setup[: len(prepare)] == prepare
    assert "scripts/migrate.py" in setup[-1]


def test_run_is_an_alias_of_dev() -> None:
    assert run_make("run") == run_make("dev")


def test_help_lists_every_target() -> None:
    makefile = (PROJECT_ROOT / "Makefile").read_text()
    targets = [
        line.split(":")[0]
        for line in makefile.splitlines()
        if line[:1].isalpha() and ":" in line and "## " in line
    ]
    listed = subprocess.run(
        ["make", "help"], cwd=PROJECT_ROOT, capture_output=True, text=True, check=True
    ).stdout

    assert {"setup", "migrate"} <= set(targets)
    for target in targets:
        assert f"  {target} " in listed
