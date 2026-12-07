"""`make migrate`: upgrade the local database; a foreign revision stops with a one-line fix."""

import subprocess
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from alembic.script import ScriptDirectory
from sqlalchemy import text
from sqlmodel import create_engine

from app.config import PROJECT_ROOT
from app.db import ALEMBIC_INI
from tests.scratch_repo import load_script

migrate_script = load_script("migrate")


@pytest.fixture
def database(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    path = tmp_path / "scratch.db"
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{path}")
    return path


def stamped_revision(path: Path) -> str | None:
    with create_engine(f"sqlite:///{path}").connect() as connection:
        return connection.execute(text("SELECT version_num FROM alembic_version")).scalar()


def test_a_new_database_is_migrated_to_head(database: Path) -> None:
    assert migrate_script.main() == 0
    assert stamped_revision(database) == migrate_script.head_revision()


def test_a_database_that_is_behind_is_upgraded_to_head(database: Path) -> None:
    config = Config(ALEMBIC_INI)
    previous = ScriptDirectory.from_config(config).get_revision("head").down_revision
    assert isinstance(previous, str)
    command.upgrade(config, previous)
    assert stamped_revision(database) == previous

    assert migrate_script.main() == 0

    assert stamped_revision(database) == migrate_script.head_revision()


def test_migrating_twice_succeeds(database: Path) -> None:
    assert migrate_script.main() == 0
    assert migrate_script.main() == 0


def test_a_database_stamped_with_an_unknown_revision_stops_with_one_line_naming_make_seed(
    database: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert migrate_script.main() == 0
    with create_engine(f"sqlite:///{database}").begin() as connection:
        connection.execute(text("UPDATE alembic_version SET version_num = 'from_another_branch'"))
    capsys.readouterr()

    assert migrate_script.main() == 1

    # pytest's log capture echoes alembic's INFO lines on stderr; the message is one line.
    messages = [line for line in capsys.readouterr().err.splitlines() if "INFO" not in line]
    assert len(messages) == 1
    assert "make seed" in messages[0]
    assert "from_another_branch" in messages[0]
    assert stamped_revision(database) == "from_another_branch"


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
        lines, ["uv sync", "scripts/build_css.py", "scripts/seed_demo.py", "fastapi dev"]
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
