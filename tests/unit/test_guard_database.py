"""The PreToolUse hook that keeps an agent's alembic, seed and app commands off the
developer's `waystack-dev.db` (D34)."""

import json
import subprocess
import sys

import pytest

from app.config import PROJECT_ROOT

HOOK = PROJECT_ROOT / ".claude" / "hooks" / "guard_database.py"
AGENT = "DATABASE_URL=sqlite:///waystack-agent.db"


def run_hook(command: str, env_url: str | None = None) -> subprocess.CompletedProcess[str]:
    env = {"PATH": "/usr/bin:/bin"}
    if env_url is not None:
        env["DATABASE_URL"] = env_url
    return subprocess.run(
        [sys.executable, str(HOOK)],
        input=json.dumps({"tool_name": "Bash", "tool_input": {"command": command}}),
        capture_output=True,
        text=True,
        env=env,
        check=False,
    )


@pytest.mark.parametrize(
    "command",
    [
        "uv run alembic upgrade head",
        "uv run alembic revision --autogenerate -m x",
        "uv run python scripts/seed_demo.py --yes",
        "uv run python scripts/migrate.py",
        "uv run fastapi dev app/main.py",
        "uv run fastapi run app/main.py",
        "uv run uvicorn app.main:app",
        "make dev",
        "make seed && make migrate",
        "cd x && uv run alembic upgrade head",
        "DATABASE_URL=sqlite:///waystack-dev.db uv run alembic upgrade head",
        "DATABASE_URL=sqlite:////abs/waystack.db uv run alembic upgrade head",
        'DATABASE_URL="" uv run alembic upgrade head',
        "export DATABASE_URL=sqlite:///waystack-dev.db; uv run fastapi dev app/main.py",
        "uv run --with y --python 3.12 --directory . alembic upgrade head",
        "uv run --env-file vars.txt alembic upgrade head",
        "uv run alembic -c alembic.ini upgrade head",
        "uv run alembic -x data=1 -n main upgrade head",
        "uv run python -m scripts.seed_demo --yes",
        "uv run python -m scripts.migrate",
        "uv run python -u scripts/seed_demo.py --yes",
        'bash -c "uv run alembic upgrade head"',
        "sh -c 'make dev'",
        "echo ok\nuv run alembic upgrade head",
    ],
)
def test_a_command_on_the_dev_database_or_none_is_blocked(command: str) -> None:
    result = run_hook(command)

    assert result.returncode == 2
    assert "waystack-agent.db" in result.stderr
    assert len(result.stderr.strip().splitlines()) == 1


@pytest.mark.parametrize(
    "command",
    [
        f"{AGENT} uv run alembic upgrade head",
        f"{AGENT} uv run python scripts/seed_demo.py --yes --configured-database",
        f"{AGENT} uv run fastapi dev app/main.py",
        f"{AGENT} make migrate",
        f"export {AGENT}; uv run alembic upgrade head",
        f"env {AGENT} uv run alembic heads",
        "DATABASE_URL=sqlite:////tmp/scratch.db uv run alembic upgrade head",
        "uv run pytest -m 'not wip'",
        "uv run alembic heads",
        "uv run alembic check --help",
        "make -n dev",
        "make -n migrate",
        "make test",
        "git status",
        "cat scripts/migrate.py",
        "uv run ruff check",
        "grep -rn alembic app",
        "ls migrations",
        f"{AGENT} uv run --env-file vars.txt --directory . alembic -c alembic.ini upgrade head",
        f'bash -c "{AGENT} uv run alembic upgrade head"',
        'git commit -m "Run make dev, then uv run alembic upgrade head"',
        "git commit -F - <<'MSG'\nDocument it\n\nmake dev; uv run alembic upgrade head\nMSG",
        "git commit -m \"$(cat <<'EOF'\nSubject\n\nmake dev && make seed\nEOF\n)\"",
        'gh pr create --body "Run uv run alembic upgrade head\nand make seed"',
        "cat <<EOF\nmake dev\nuv run alembic upgrade head\nEOF",
    ],
)
def test_other_commands_pass(command: str) -> None:
    assert run_hook(command).returncode == 0


def test_the_environment_of_the_session_counts() -> None:
    command = "uv run alembic upgrade head"

    assert run_hook(command, env_url="sqlite:///waystack-agent.db").returncode == 0
    assert run_hook(command, env_url="sqlite:///waystack-dev.db").returncode == 2


def test_a_command_inline_wins_over_the_environment() -> None:
    command = "DATABASE_URL=sqlite:///waystack-dev.db uv run alembic upgrade head"

    assert run_hook(command, env_url="sqlite:///waystack-agent.db").returncode == 2


def test_other_tools_and_bad_input_pass() -> None:
    result = subprocess.run(
        [sys.executable, str(HOOK)],
        input=json.dumps({"tool_name": "Read", "tool_input": {}}),
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0
    assert (
        subprocess.run(
            [sys.executable, str(HOOK)],
            input="not json",
            capture_output=True,
            text=True,
            check=False,
        ).returncode
        == 0
    )
