"""Helpers for testing the repo's standalone scripts and hooks against scratch git repos."""

import importlib.util
import subprocess
import sys
from pathlib import Path
from types import ModuleType

from app.config import PROJECT_ROOT


def load_script(name: str) -> ModuleType:
    """Import `scripts/<name>.py`, which is not a package."""
    spec = importlib.util.spec_from_file_location(name, PROJECT_ROOT / "scripts" / f"{name}.py")
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module  # dataclasses look their module up here
    spec.loader.exec_module(module)
    return module


def git(repo: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-c", "user.name=Test", "-c", "user.email=test@example.com", *args],
        cwd=repo,
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()


def init_repo(repo: Path) -> Path:
    repo.mkdir(parents=True, exist_ok=True)
    git(repo, "init", "-q", "-b", "main")
    return repo


def commit(repo: Path, message: str) -> str:
    git(repo, "commit", "--allow-empty", "--no-verify", "-q", "-m", message)
    return git(repo, "rev-parse", "--short=7", "HEAD")
