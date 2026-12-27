"""The run path: Makefile targets (dry run) and the Docker files."""

import re
import shutil
from pathlib import Path

import pytest

from tests.makefile import make

ROOT = Path(__file__).parents[2]
TARGETS = [
    "help", "dev", "run", "check-env", "seed", "test", "test-postgres", "lint", "css",
    "db", "db-down", "up", "down", "website", "openapi", "test-website",
    "seed-docker", "seed-docker-test",
]  # fmt: skip

needs_make = pytest.mark.skipif(shutil.which("make") is None, reason="make is not installed")


@needs_make
def test_help_is_the_default_target_and_lists_every_target() -> None:
    result = make()

    assert result.returncode == 0
    listed = set(re.findall(r"^\s*(\S+)\s", result.stdout, re.MULTILINE))
    assert set(TARGETS) <= listed


@needs_make
def test_dev_checks_the_env_then_seeds_then_serves() -> None:
    lines = make("-n", "dev").stdout.splitlines()

    steps = [
        next(i for i, line in enumerate(lines) if marker in line)
        for marker in ("check_env.py", "seed_demo.py --yes", "bin/vite", "fastapi dev app/main.py")
    ]
    assert steps == sorted(steps)


@needs_make
def test_only_seed_resets_an_earlier_sqlite_file() -> None:
    assert "--keep-sqlite-file" in make("-n", "dev").stdout
    assert "--keep-sqlite-file" not in make("-n", "seed").stdout


@needs_make
def test_run_is_an_alias_of_dev() -> None:
    assert make("-n", "run").stdout == make("-n", "dev").stdout


def test_the_docker_context_leaves_out_secrets_and_local_state() -> None:
    ignored = (ROOT / ".dockerignore").read_text().splitlines()

    assert {"**/.env", "**/.env.*", ".venv/", "agent-logs/", "trials/", "*.db"} <= set(ignored)
    assert {line for line in ignored if line.startswith("!")} == {
        f"!**/.env.{template}" for template in ("example", "sample", "template")
    }
    assert {"frontend/node_modules/", "frontend/dist/"} <= set(ignored)
    assert "**/deletions-*.jsonl" in ignored


def test_the_image_runs_as_a_non_root_user_with_no_node_and_no_env_file() -> None:
    dockerfile = (ROOT / "Dockerfile").read_text()
    image = dockerfile[dockerfile.rindex("\nFROM ") :]  # the last stage is the image

    assert re.search(r"^USER (?!root)\S+", image, re.MULTILINE)
    assert "uv sync --frozen --no-dev" in dockerfile
    assert not re.search(r"\b(npm|node)\b", image)
    assert not re.search(r"\.env\b", dockerfile)


def test_the_image_has_the_built_website_and_not_its_source() -> None:
    dockerfile = (ROOT / "Dockerfile").read_text()

    assert "COPY --chown=waystack --exclude=frontend . /app" in dockerfile
    assert "--from=website /website/dist /app/frontend/dist" in dockerfile


def test_compose_reads_the_env_file_and_keeps_the_database_on_a_named_volume() -> None:
    compose = (ROOT / "compose.yaml").read_text()

    assert "env_file:" in compose
    assert re.search(r"^\s+- waystack-dev:/data", compose, re.MULTILINE)
    assert re.search(r"^volumes:\n  waystack-dev:", compose, re.MULTILINE)


@needs_make
def test_seed_docker_restarts_the_app_so_it_sees_the_new_database() -> None:
    lines = make("-n", "seed-docker").stdout.splitlines()

    seed = next(i for i, line in enumerate(lines) if "seed_demo.py" in line)
    restart = next(i for i, line in enumerate(lines) if "compose restart" in line)
    assert seed < restart
